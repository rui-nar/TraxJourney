// Issue #679: after a rename the trip screen kept the old name in its URL
// and 404'd. The notifier now records a successful rename for the screen to
// follow (D2), applies a rename only to the trip it still holds (D2b, review
// R2-1), and logs a background check that a rename stopped (D5, R1-3).

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

const _trip = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
const _other = ProjectRef(id: 'B', name: 'B', role: 'owner');

/// Names the server refuses as taken.
const _taken = 'Taken';

/// Every non-GET request but the rename, as `METHOD path`.
late List<String> writes;

/// Answers the rename PUT when completed; null answers at once.
Completer<void>? renameGate;

http.Response _json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status);

ApiClient _api() => ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        final path = req.url.path;
        if (req.method == 'PUT' &&
            RegExp(r'^/api/projects/[^/]+$').hasMatch(path)) {
          await renameGate?.future;
          final newName =
              (jsonDecode(req.body) as Map<String, dynamic>)['new_name'];
          if (newName == _taken) {
            return _json({'detail': "Project '$_taken' already exists"}, 409);
          }
          return _json({'name': newName});
        }
        if (req.method != 'GET') {
          writes.add('${req.method} $path');
          if (path.endsWith('/day-meta')) return _json({'day_meta': {}});
          return _json({});
        }
        if (path.endsWith('/meta')) {
          final name = path.split('/')[3];
          return _json({'name': Uri.decodeComponent(name), 'activities': [],
            'items': [], 'people': [], 'groups': []});
        }
        if (path == '/api/geo/project/low-res' || path == '/api/geo/project') {
          return _json({'type': 'FeatureCollection', 'features': []});
        }
        return _json({});
      }),
    );

void main() {
  late ApiClient realApi;

  setUp(() {
    projectDataCache.resetForTest();
    writes = [];
    renameGate = null;
    realApi = api;
    api = _api();
  });
  tearDown(() => api = realApi);

  ProjectNotifier notifier() => ProjectNotifier(ProjectService())..ref = _trip;

  test('a successful rename is taken once, by the renamed trip', () async {
    final n = notifier();

    expect(await n.renameProject('Alps'), 'Alps');

    expect(n.pendingRenameFrom, _trip);
    expect(n.takeRename(_trip), const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner'));
    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
  });

  test('another trip cannot take the rename, and it stays recorded', () async {
    final n = notifier();
    await n.renameProject('Alps');

    expect(n.takeRename(_other), isNull);
    // Same name, another owner: not the renamed trip either.
    expect(n.takeRename(const ProjectRef(id: 'Trip', name: 'Trip', ownerId: 7, role: 'owner')), isNull);

    expect(n.pendingRenameFrom, _trip);
    expect(n.takeRename(_trip), const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner'));
  });

  test('a second rename before the first is taken keeps the first origin '
      '(U2R1-1)', () async {
    final n = notifier();
    await n.renameProject('Alps');
    await n.renameProject('Beta');

    expect(n.projectName, 'Beta');
    expect(n.pendingRenameFrom, _trip);
    expect(n.takeRename(const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner')), isNull);
    expect(n.takeRename(_trip), const ProjectRef(id: 'Beta', name: 'Beta', role: 'owner'));
  });

  test('a refused rename records nothing', () async {
    final n = notifier();

    expect(await n.renameProject(_taken), isNull);

    expect(n.error, "Project '$_taken' already exists");
    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
    expect(n.projectName, 'Trip');
  });

  test('a load drops a rename not yet taken', () async {
    final n = notifier();
    await n.renameProject('Alps');

    await n.load(const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner'));

    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
  });

  test('a clear drops a rename not yet taken', () async {
    final n = notifier();
    await n.renameProject('Alps');

    n.clear();

    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
  });

  test('a rename answering after another trip was opened leaves that trip '
      'alone (R2-1)', () async {
    final n = notifier();
    renameGate = Completer<void>();
    var notified = 0;

    final renaming = n.renameProject('Alps');
    await n.load(_other);
    n.addListener(() => notified++);
    renameGate!.complete();

    expect(await renaming, isNull);
    expect(n.ref, _other);
    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
    expect(notified, 0);

    await n.saveLanguages(['fr']);
    await n.saveDayMeta(days: {
      '2026-06-01': {'note': 'x'},
    });
    expect(writes, ['PUT /api/projects/B/languages',
      'PATCH /api/projects/B/day-meta']);
  });

  test('a refused rename answering after another trip was opened sets no '
      'error on it (R2-1)', () async {
    final n = notifier();
    renameGate = Completer<void>();

    final renaming = n.renameProject(_taken);
    await n.load(_other);
    renameGate!.complete();

    expect(await renaming, isNull);
    expect(n.ref, _other);
    expect(n.error, isNull);
  });

  group('a background check stopped under a rename (R1-3)', () {
    late List<String?> logged;

    setUp(() {
      logged = [];
      final realDebugPrint = debugPrint;
      debugPrint = (m, {wrapWidth}) => logged.add(m);
      addTearDown(() => debugPrint = realDebugPrint);
    });

    test('is logged by the degraded-route check, across a reload', () async {
      final n = notifier();
      await n.renameProject('Alps');

      await n.checkDegradedRouteUpgrade(_trip);
      // The trip screen follows the rename with a load under the new name.
      await n.load(const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner'));
      await n.checkDegradedRouteUpgrade(_trip);

      expect(logged, hasLength(2));
      expect(logged.first, contains('degraded-route check'));
      expect(logged.first, contains('"Trip"'));
      expect(logged.first, contains('"Alps"'));
    });

    test('is logged by the activity refresh poll', () async {
      final n = notifier();

      final polling = n.refreshActivity(1,
          pollInterval: const Duration(milliseconds: 50));
      await n.renameProject('Alps');
      await polling;

      expect(logged, hasLength(1));
      expect(logged.single, contains('activity refresh poll'));
      expect(logged.single, contains('"Trip"'));
    });

    test('is not logged when the owner only switched to another of their '
        'trips (U2R1-2)', () async {
      final n = notifier();

      final polling = n.refreshActivity(1,
          pollInterval: const Duration(milliseconds: 50));
      await n.load(_other);
      await polling;
      await n.checkDegradedRouteUpgrade(_trip);

      expect(logged, isEmpty);
    });

    test('is not logged for a trip other than the renamed one', () async {
      final n = notifier();
      await n.renameProject('Alps');
      await n.load(_other);

      // Neither the renamed trip under another one, nor another trip under
      // the renamed one.
      await n.checkDegradedRouteUpgrade(_trip);
      n.ref = const ProjectRef(id: 'Alps', name: 'Alps', role: 'owner');
      await n.checkDegradedRouteUpgrade(_other);

      expect(logged, isEmpty);
    });
  });
}
