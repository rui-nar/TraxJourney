// Map memory-marker thumbnails load through the notifier — issue #703.
//
// `_MarkerThumbImage` keeps its ConcurrencyGate, byte cache and cacheWidth
// bound (one request per marker once crashed the production API); only the
// byte fetch moved, to `ProjectNotifier.photoBytes`. So a session-ended 401
// on a thumbnail signs the device out, and the public share view, whose
// override sends no token, still sends none.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_map_animations/flutter_map_animations.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/map_panel.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/shared/shared_project_screen.dart';

import '../helpers/signed_in.dart';

const _base = 'https://api.test';

final _png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
    'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');

http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

/// The static byte cache and gate live for the whole test run, so every test
/// uses memory ids of its own.
Map<String, dynamic> _memoryItem(String id, int n) => {
      'item_type': 'memory',
      'memory': {
        'id': id,
        'lat': 47.0 + n * 0.01,
        'lon': 11.0 + n * 0.01,
        'date': '2026-06-01',
        'photos': <String>['u$n'],
      },
    };

void _fill(ProjectNotifier n, String prefix, int count) {
  n
    ..ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner')
    ..geoFacetWriter.replaceKeepingLod(
        const {'type': 'FeatureCollection', 'features': <dynamic>[]})
    ..itemsFacetWriter.setItems([
      for (var i = 0; i < count; i++) _memoryItem('$prefix$i', i),
    ])
    ..isLoading = false;
}

Widget _panel(ProjectNotifier notifier, AnimatedMapController controller) =>
    MaterialApp(
      home: Scaffold(
        body: ListenableBuilder(
          listenable: notifier,
          builder: (_, _) => MapPanel(
            notifier: notifier,
            mapController: controller,
            basemapUrl: 'https://example.invalid/{z}/{x}/{y}.png',
          ),
        ),
      ),
    );

void main() {
  late ApiClient savedApi;
  late String token;
  late int fired;
  late List<http.Request> sent;
  late Future<http.Response> Function(http.Request) respond;

  // flutter_map's tile layer asks path_provider for a cache directory.
  setUpAll(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
            const MethodChannel('plugins.flutter.io/path_provider'),
            (_) async => Directory.systemTemp.path);
  });

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    savedApi = api;
    token = fakeJwt(sub: 7);
    fired = 0;
    sent = [];
    api = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) {
          sent.add(req);
          return respond(req);
        }))
      ..setToken(token)
      ..onSessionEnded = () => fired++;
  });

  tearDown(() => api = savedApi);

  Future<AnimatedMapController> pumpPanel(
      WidgetTester tester, ProjectNotifier notifier) async {
    tester.view.physicalSize = const Size(800, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final controller = AnimatedMapController(vsync: const TestVSync());
    addTearDown(controller.dispose);
    await tester.pumpWidget(_panel(notifier, controller));
    return controller;
  }

  /// Lets the marker loaders (a disk-cache miss, then the gated fetch) run.
  Future<void> settle(WidgetTester tester) async {
    for (var i = 0; i < 5; i++) {
      await tester.runAsync(() => Future<void>.delayed(
          const Duration(milliseconds: 20)));
      await tester.pump();
    }
  }

  testWidgets('a marker thumbnail is fetched with the token', (tester) async {
    respond = (_) async => http.Response.bytes(_png, 200);
    final notifier = ProjectNotifier(ProjectService());
    _fill(notifier, 'tok-', 1);

    await pumpPanel(tester, notifier);
    await settle(tester);

    expect(sent.map((r) => r.url.toString()),
        [notifier.photoThumbUrl('tok-0', 'u0')]);
    expect(sent.single.headers['Authorization'], 'Bearer $token');
    expect(fired, 0);
  });

  testWidgets('a session-ended 401 on a marker thumbnail fires onSessionEnded',
      (tester) async {
    respond = (_) async => _sessionEnded();
    final notifier = ProjectNotifier(ProjectService());
    _fill(notifier, 'end-', 1);

    await pumpPanel(tester, notifier);
    await settle(tester);

    expect(fired, 1);
  });

  testWidgets('a plain 401 and a 404 do not fire it', (tester) async {
    respond = (req) async => req.url.path.contains('plain-')
        ? http.Response('{"detail":"Not authenticated"}', 401,
            headers: {'www-authenticate': 'Bearer'})
        : http.Response('{"detail":"Not found"}', 404);
    final notifier = ProjectNotifier(ProjectService());
    _fill(notifier, 'plain-', 1);
    await pumpPanel(tester, notifier);
    await settle(tester);

    final other = ProjectNotifier(ProjectService());
    _fill(other, 'missing-', 1);
    await pumpPanel(tester, other);
    await settle(tester);

    expect(sent, hasLength(2));
    expect(fired, 0);
  });

  testWidgets('at most 8 thumbnails are in flight, and a rebuild refetches none',
      (tester) async {
    const count = 12;
    final gates = <Completer<void>>[];
    var inFlight = 0;
    var peak = 0;
    respond = (_) async {
      inFlight++;
      if (inFlight > peak) peak = inFlight;
      final gate = Completer<void>();
      gates.add(gate);
      await gate.future;
      inFlight--;
      return http.Response.bytes(_png, 200);
    };
    final notifier = ProjectNotifier(ProjectService());
    _fill(notifier, 'gate-', count);

    await pumpPanel(tester, notifier);
    await settle(tester);

    expect(sent, hasLength(8), reason: 'the gate holds back the other four');
    expect(peak, 8);

    // Release the gate one request at a time until every thumbnail is in.
    var released = 0;
    while (released < count) {
      if (released < gates.length) {
        gates[released++].complete();
      }
      await settle(tester);
    }
    expect(sent, hasLength(count));
    expect(peak, lessThanOrEqualTo(8));

    final fetched = sent.length;
    notifier.notifyListeners();
    await settle(tester);
    expect(sent, hasLength(fetched), reason: 'a rebuild makes no new fetches');
  });

  testWidgets('the public share view sends no Authorization header',
      (tester) async {
    final shareRequests = <http.Request>[];
    await http.runWithClient(() async {
      final notifier = SharedProjectNotifier('share-tok');
      _fill(notifier, 'shr-', 2);

      await pumpPanel(tester, notifier);
      await settle(tester);
    },
        () => MockClient((req) async {
              if (req.url.host == 'api.test') shareRequests.add(req);
              return http.Response.bytes(_png, 200);
            }));

    expect(shareRequests, hasLength(2));
    for (final r in shareRequests) {
      expect(r.url.path, startsWith('/api/share/share-tok/photos/'));
      expect(r.headers.keys.map((k) => k.toLowerCase()),
          isNot(contains('authorization')));
    }
    expect(sent, isEmpty, reason: 'nothing goes through the signed-in api');
  });
}
