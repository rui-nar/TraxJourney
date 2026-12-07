// The encryption catch-up pass that runs after a load is one per trip, and a
// trip is its id (issue #681, D9): two trips with the same name each get a
// pass, and a rename mid-pass does not start a second one for the same trip.
//
// The pass is held at its first `GET …/track` so the test can see which
// passes are running. The full pass is covered by
// test/crypto/encryption_catch_up_test.dart.

import 'dart:async';
import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/crypto/encryption.dart';
import 'package:traxjourney_client/src/crypto/encryption_service.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

/// Each trip's name, by id.
late Map<String, String> _names;

/// Every `GET …/track`, by path.
late List<String> _trackGets;

/// Holds every `GET …/track` until completed.
late Completer<void> _trackGate;

http.Response _json(Object body, [int status = 200]) =>
    http.Response(jsonEncode(body), status);

Future<http.Response> _handle(http.Request req) async {
  final path = req.url.path;
  if (path.startsWith('/api/encryption/')) return _json({});
  final meta = RegExp(r'^/api/projects/([^/]+)/meta$').firstMatch(path);
  if (req.method == 'GET' && meta != null) {
    return _json({
      'name': _names[meta.group(1)],
      'lock_version': 10,
      'caller_role': 'owner',
      'activities': [
        {
          'id': -5,
          'name': 'Col du Galibier',
          'type': 'Ride',
          'start_date_local': '2026-01-01T09:00:00',
          'plain_fields': ['name'],
        },
      ],
      'items': [
        {'item_type': 'activity', 'activity_id': -5},
      ],
    });
  }
  if (req.method == 'GET' && path.endsWith('/track')) {
    _trackGets.add(path);
    await _trackGate.future;
    return http.Response('not found', 404);
  }
  if (path.startsWith('/api/geo/')) {
    return _json({'type': 'FeatureCollection', 'features': []});
  }
  return http.Response('not found', 404);
}

/// A session token for [userId], shaped like the server's JWT.
String _token(int userId) {
  String part(Object json) => base64Url.encode(utf8.encode(jsonEncode(json)));
  return '${part({'alg': 'HS256'})}.${part({'sub': '$userId'})}.sig';
}

void main() {
  setUpAll(() {
    // Before anything touches `encryption`: it keeps the client it first sees.
    api = ApiClient(baseUrl: '', httpClient: MockClient(_handle));
  });

  setUp(() async {
    projectDataCache.resetForTest();
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    _names = {'t1': 'Trip', 't2': 'Trip'};
    _trackGets = [];
    _trackGate = Completer<void>();
    api.setToken(_token(1));
    await encryption.enable(const RecoveryKeyChoice());
  });

  tearDown(() => encryption.lock());

  Future<void> settle(ProjectNotifier n) async {
    if (!_trackGate.isCompleted) _trackGate.complete();
    await n.catchUpSettled();
    await pumpEventQueue();
    await n.catchUpSettled();
  }

  test('two trips with the same name each get their own pass', () async {
    final n = ProjectNotifier(ProjectService());

    await n.load(const ProjectRef.fromUrl('t1'));
    await pumpEventQueue();
    await n.load(const ProjectRef.fromUrl('t2'));
    await pumpEventQueue();

    expect(_trackGets, [
      '/api/projects/t1/activities/-5/track',
      '/api/projects/t2/activities/-5/track',
    ]);
    await settle(n);
  });

  test('a rename mid-pass does not start a second pass', () async {
    final n = ProjectNotifier(ProjectService());
    await n.load(const ProjectRef.fromUrl('t1'));
    await pumpEventQueue();
    expect(_trackGets, ['/api/projects/t1/activities/-5/track']);

    _names['t1'] = 'Alps';
    await n.reloadDetailsOnly(n.ref!.copyWith(name: 'Alps'));
    await pumpEventQueue();

    expect(n.projectName, 'Alps');
    expect(_trackGets, ['/api/projects/t1/activities/-5/track']);
    await settle(n);
  });
}
