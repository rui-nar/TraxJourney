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

const _trip = ProjectRef(name: 'Trip');
const _other = ProjectRef(name: 'B');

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
        if (req.method == 'PUT' && path == '/api/projects/Trip') {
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
    expect(n.takeRename(_trip), const ProjectRef(name: 'Alps'));
    expect(n.pendingRenameFrom, isNull);
    expect(n.takeRename(_trip), isNull);
  });

  test('another trip cannot take the rename, and it stays recorded', () async {
    final n = notifier();
    await n.renameProject('Alps');

    expect(n.takeRename(_other), isNull);
    // Same name, another owner: not the renamed trip either.
    expect(n.takeRename(const ProjectRef(name: 'Trip', ownerId: 7)), isNull);

    expect(n.pendingRenameFrom, _trip);
    expect(n.takeRename(_trip), const ProjectRef(name: 'Alps'));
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

    await n.load(const ProjectRef(name: 'Alps'));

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

  test('a degraded-route check stopped by a rename is logged (R1-3)',
      () async {
    final n = notifier();
    await n.renameProject('Alps');
    final logged = <String?>[];
    final realDebugPrint = debugPrint;
    debugPrint = (m, {wrapWidth}) => logged.add(m);
    addTearDown(() => debugPrint = realDebugPrint);

    await n.checkDegradedRouteUpgrade(_trip);
    // Another owner's trip cannot have been renamed into this one.
    await n.checkDegradedRouteUpgrade(const ProjectRef(name: 'B', ownerId: 7));

    expect(logged, hasLength(1));
    expect(logged.single, contains('"Trip"'));
    expect(logged.single, contains('"Alps"'));
  });
}
