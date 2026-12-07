// Issue #681: a trip is addressed by its id, so a rename is only a name
// change. Every request after it still goes to the same trip, and a check
// that captured the trip before it still runs (D10). #679's rename record and
// URL follow are gone with the problem they worked around.

import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

const _trip = ProjectRef(id: 't1', name: 'Trip', role: 'owner');
const _other = ProjectRef(id: 't2', name: 'B', role: 'owner');

/// Names the server refuses as taken.
const _taken = 'Taken';

/// Every request but the rename, as `METHOD path`.
late List<String> requests;

/// The trip's name on the server.
late String serverName;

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
          serverName = newName as String;
          return _json({'trip_id': path.split('/')[3], 'name': newName});
        }
        requests.add('${req.method} $path');
        if (req.method != 'GET') {
          if (path.endsWith('/day-meta')) return _json({'day_meta': {}});
          return _json({});
        }
        if (path.endsWith('/meta')) {
          return _json({'name': serverName, 'owner_id': 1,
            'caller_role': 'owner', 'activities': [], 'items': [],
            'people': [], 'groups': []});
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
    requests = [];
    serverName = 'Trip';
    renameGate = null;
    realApi = api;
    api = _api();
  });
  tearDown(() => api = realApi);

  ProjectNotifier notifier() => ProjectNotifier(ProjectService())..ref = _trip;

  test('a rename changes the name, and nothing else', () async {
    final n = notifier();

    expect(await n.renameProject('Alps'), 'Alps');

    expect(n.projectName, 'Alps');
    expect(n.ref!.id, 't1');
    expect(n.ref!.role, 'owner');
    expect(n.error, isNull);
  });

  test('after a rename every request still goes to the same trip', () async {
    final n = notifier();
    await n.renameProject('Alps');

    await n.saveLanguages(['fr']);
    await n.saveDayMeta(days: {
      '2026-06-01': {'note': 'x'},
    });
    await n.load(n.ref!);
    await n.checkDegradedRouteUpgrade(n.ref!);

    final tripRequests =
        requests.where((r) => r.contains('/api/projects/')).toList();
    expect(tripRequests, isNotEmpty);
    expect(tripRequests.every((r) => r.contains('/api/projects/t1/')), isTrue,
        reason: '$tripRequests');
    expect(n.projectName, 'Alps');
  });

  test('a check that captured the trip before the rename is not refused',
      () async {
    final n = notifier();
    final captured = n.ref!;
    await n.checkDegradedRouteUpgrade(captured); // the baseline
    requests.clear();

    await n.renameProject('Alps');
    await n.checkDegradedRouteUpgrade(captured);

    expect(requests, ['GET /api/projects/t1/meta']);
  });

  test('an activity refresh poll that began before the rename keeps polling',
      () async {
    final n = notifier();

    final polling = n.refreshActivity(1,
        pollInterval: const Duration(milliseconds: 20),
        pollTimeout: const Duration(milliseconds: 200));
    await n.renameProject('Alps');
    await polling;

    expect(requests.where((r) => r == 'GET /api/projects/t1/meta'),
        isNotEmpty,
        reason: 'the poll ran after the rename: $requests');
  });

  test('a refused rename changes nothing and says why', () async {
    final n = notifier();

    expect(await n.renameProject(_taken), isNull);

    expect(n.error, "Project '$_taken' already exists");
    expect(n.projectName, 'Trip');
    expect(n.ref!.id, 't1');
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
    expect(n.ref!.id, 't2');
    expect(notified, 0);

    requests.clear();
    await n.saveLanguages(['fr']);
    await n.saveDayMeta(days: {
      '2026-06-01': {'note': 'x'},
    });
    expect(requests.where((r) => !r.startsWith('GET ')),
        ['PUT /api/projects/t2/languages', 'PATCH /api/projects/t2/day-meta']);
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

  test('a rename answering after a reload of the same trip keeps what the '
      'reload learnt', () async {
    final n = ProjectNotifier(ProjectService())
      ..ref = const ProjectRef.fromUrl('t1');
    renameGate = Completer<void>();

    final renaming = n.renameProject('Alps');
    await n.load(const ProjectRef.fromUrl('t1'));
    expect(n.ref!.role, 'owner', reason: 'the body gave the role');
    renameGate!.complete();
    await renaming;

    expect(n.projectName, 'Alps');
    expect(n.ref!.role, 'owner');
    expect(n.ref!.ownerId, 1);
  });
}
