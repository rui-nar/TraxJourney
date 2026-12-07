/// The notifier hands out photos, not the token — issue #703.
///
/// A trip's photos load through [api], so a session-ended 401 on one signs
/// the device out. A public share's photos need no session, so the share view
/// sends none, even to a signed-in viewer.
library;

import 'package:flutter/painting.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/api/api_image.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/shared/shared_project_screen.dart';

import '../helpers/signed_in.dart';

const _base = 'https://api.test';

http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

void main() {
  late ApiClient savedApi;
  late List<http.Request> sent;
  late http.Response Function() respond;
  late int fired;
  late String token;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    savedApi = api;
    sent = [];
    fired = 0;
    token = fakeJwt(sub: 7);
    api = ApiClient(
        baseUrl: _base,
        httpClient: MockClient((req) async {
          sent.add(req);
          return respond();
        }))
      ..setToken(token)
      ..onSessionEnded = () => fired++;
  });

  tearDown(() => api = savedApi);

  group('ProjectNotifier', () {
    test('photoBytes fetches through api with the token', () async {
      respond = () => http.Response.bytes([1, 2, 3], 200);
      final n = ProjectNotifier(ProjectService());
      final url = n.photoThumbUrl('m1', 'u1');

      expect(await n.photoBytes(url), [1, 2, 3]);
      expect(sent.single.url.toString(), url,
          reason: 'getRaw is given the path, not baseUrl twice');
      expect(sent.single.headers['Authorization'], 'Bearer $token');
    });

    test('a session-ended 401 on photoBytes fires onSessionEnded', () async {
      respond = _sessionEnded;
      final n = ProjectNotifier(ProjectService());

      await expectLater(n.photoBytes(n.photoThumbUrl('m1', 'u1')),
          throwsA(isA<ApiException>()));
      expect(fired, 1);
    });

    test('a 404 on photoBytes throws and does not fire it', () async {
      respond = () => http.Response('{"detail":"Not found"}', 404);
      final n = ProjectNotifier(ProjectService());

      await expectLater(n.photoBytes(n.photoThumbUrl('m1', 'u1')),
          throwsA(isA<ApiException>()));
      expect(fired, 0);
    });

    test('photoImage loads through api', () {
      final n = ProjectNotifier(ProjectService());
      final url = n.photoFullUrl('m1', 'u1');

      expect(n.photoImage(url), ApiImage(api, url));
    });
  });

  group('SharedProjectNotifier, with a signed-in viewer', () {
    test('photoBytes sends no Authorization header', () async {
      final shareRequests = <http.Request>[];
      final n = SharedProjectNotifier('share-tok');
      final url = n.photoThumbUrl('m1', 'u1');

      final bytes = await http.runWithClient(
          () => n.photoBytes(url),
          () => MockClient((req) async {
                shareRequests.add(req);
                return http.Response.bytes([4, 5], 200);
              }));

      expect(bytes, [4, 5]);
      expect(shareRequests.single.url.toString(), url);
      expect(shareRequests.single.headers.keys.map((k) => k.toLowerCase()),
          isNot(contains('authorization')));
      expect(sent, isEmpty, reason: 'nothing goes through the signed-in api');
    });

    test('photoBytes throws on a non-2xx answer', () async {
      final n = SharedProjectNotifier('share-tok');

      await expectLater(
          http.runWithClient(() => n.photoBytes(n.photoThumbUrl('m1', 'u1')),
              () => MockClient((_) async => http.Response('', 404))),
          throwsA(isA<Exception>()));
    });

    test('photoImage is a NetworkImage with no headers', () {
      final n = SharedProjectNotifier('share-tok');
      final url = n.photoFullUrl('m1', 'u1');

      final image = n.photoImage(url);

      expect(image, isA<NetworkImage>());
      expect((image as NetworkImage).url, url);
      expect(image.headers, isNull);
    });
  });
}
