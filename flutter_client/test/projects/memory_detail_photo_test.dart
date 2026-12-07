// The memory viewer's photos load through the notifier — issue #703.
//
// Its thumbnails and full-size photos come from `notifier.photoImage`, so the
// request carries the token and a session-ended 401 on one signs the device
// out. In the public share view the same widgets ask `SharedProjectNotifier`,
// which sends no token.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/memory_detail_modal.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/shared/shared_project_screen.dart';

import '../helpers/signed_in.dart';

const _base = 'https://api.test';

final _png = base64Decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0l'
    'EQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=');

const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

final _memory = <String, dynamic>{
  'id': 'm1',
  'name': 'Harbour',
  'date': '2026-06-01',
  'lat': 47.0,
  'lon': 11.0,
  'photos': <String>['u1', 'u2'],
};

http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

bool _isPhoto(http.Request r) => r.url.path.contains('/photos/');

void main() {
  late ApiClient savedApi;
  late String token;
  late int fired;
  late List<http.Request> sent;
  late http.Response Function(http.Request) respond;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    savedApi = api;
    token = fakeJwt(sub: 7);
    fired = 0;
    sent = [];
    api = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) async {
          sent.add(req);
          return respond(req);
        }))
      ..setToken(token)
      ..onSessionEnded = () => fired++;
  });

  tearDown(() {
    api = savedApi;
    PaintingBinding.instance.imageCache
      ..clear()
      ..clearLiveImages();
  });

  Future<void> openViewer(WidgetTester tester, ProjectNotifier notifier) async {
    // A photo that fails to load reports to the framework, as it does in the
    // app; the test binding also answers every NetworkImage request with 400.
    final onError = FlutterError.onError;
    FlutterError.onError = (details) {
      final e = details.exception;
      if (e is! ApiException && e is! NetworkImageLoadException) {
        onError!(details);
      }
    };
    addTearDown(() => FlutterError.onError = onError);
    tester.view.physicalSize = const Size(1200, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    notifier
      ..ref = _ref
      ..itemsFacetWriter.setItems([
        {'item_type': 'memory', 'memory': _memory},
      ])
      ..isLoading = false;
    await tester.pumpWidget(MaterialApp(
      home: Builder(
        builder: (ctx) => ElevatedButton(
          onPressed: () =>
              showMemoryDetail(ctx, notifier, _memory, readOnly: true),
          child: const Text('open'),
        ),
      ),
    ));
    await tester.tap(find.text('open'));
    for (var i = 0; i < 5; i++) {
      await tester.runAsync(
          () => Future<void>.delayed(const Duration(milliseconds: 20)));
      await tester.pump();
    }
  }

  testWidgets('its photos are fetched with the token', (tester) async {
    respond = (r) =>
        _isPhoto(r) ? http.Response.bytes(_png, 200) : http.Response('[]', 200);

    await openViewer(tester, ProjectNotifier(ProjectService()));

    final photos = sent.where(_isPhoto).toList();
    expect(photos, isNotEmpty);
    for (final r in photos) {
      expect(r.url.toString(), startsWith('$_base/api/memories/m1/photos/'));
      expect(r.headers['Authorization'], 'Bearer $token');
    }
    expect(fired, 0);
  });

  testWidgets('a session-ended 401 on a photo fires onSessionEnded',
      (tester) async {
    respond = (r) => _isPhoto(r) ? _sessionEnded() : http.Response('[]', 200);

    await openViewer(tester, ProjectNotifier(ProjectService()));

    expect(sent.where(_isPhoto), isNotEmpty);
    expect(fired, greaterThanOrEqualTo(1));
  });

  testWidgets('a 404 on a photo does not fire it', (tester) async {
    respond = (r) => _isPhoto(r)
        ? http.Response('{"detail":"Not found"}', 404)
        : http.Response('[]', 200);

    await openViewer(tester, ProjectNotifier(ProjectService()));

    expect(sent.where(_isPhoto), isNotEmpty);
    expect(fired, 0);
  });

  testWidgets('the public share view sends no Authorization header',
      (tester) async {
    respond = (_) => http.Response('[]', 200);

    await openViewer(tester, SharedProjectNotifier('share-tok'));

    final providers = tester
        .widgetList<Image>(find.byType(Image))
        .map((i) => i.image)
        .whereType<NetworkImage>()
        .toList();
    expect(providers, isNotEmpty, reason: 'the photos render as NetworkImage');
    for (final p in providers) {
      expect(p.url, startsWith('$_base/api/share/share-tok/photos/'));
      expect(p.headers, isNull);
    }
    expect(sent.where(_isPhoto), isEmpty);
  });
}
