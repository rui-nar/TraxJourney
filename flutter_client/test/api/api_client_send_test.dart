/// ApiClient's channels for requests it does not build itself — issue #703.
///
/// [ApiClient.send] carries hand-built requests (multipart uploads), and
/// [ApiClient.authorization] with [ApiClient.checkResponse] the web trip
/// upload it cannot send. Both must run the same session check as every other
/// request, and the token must never leave for another host.
library;

import 'dart:async';

import 'package:fake_async/fake_async.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:traxjourney_client/src/api/client.dart';

import '../helpers/signed_in.dart';

const _base = 'https://api.test';

/// What the server sends when the token is expired, malformed or revoked.
http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

/// FastAPI's answer to a request with no token at all.
http.Response _plain401() => http.Response('{"detail":"Not authenticated"}', 401,
    headers: {'www-authenticate': 'Bearer'});

http.Response _notFound() => http.Response('{"detail":"Not found"}', 404);

http.MultipartRequest _upload([String url = '$_base/api/memories/1/photos']) =>
    http.MultipartRequest('POST', Uri.parse(url))
      ..files.add(http.MultipartFile.fromBytes('file', [1, 2, 3],
          filename: 'a.jpg'));

void main() {
  late int fired;
  late List<http.BaseRequest> sent;
  late http.Response Function() respond;

  ApiClient client({String baseUrl = _base, String? token}) {
    final c = ApiClient(
        baseUrl: baseUrl,
        httpClient: MockClient((req) async {
          sent.add(req);
          return respond();
        }))
      ..onSessionEnded = () => fired++;
    if (token != null) c.setToken(token);
    return c;
  }

  setUp(() {
    fired = 0;
    sent = [];
    respond = () => http.Response('{}', 201);
  });

  group('send', () {
    test("attaches the current token, replacing the caller's", () async {
      final token = fakeJwt(sub: 7);
      final c = client(token: token);
      final request = _upload()..headers['authorization'] = 'Bearer stale';

      await c.send(request);

      final headers = sent.single.headers;
      expect(
          headers.keys.where((k) => k.toLowerCase() == 'authorization'),
          hasLength(1));
      expect(headers['Authorization'], 'Bearer $token');
    });

    test('sends no token when signed out', () async {
      final c = client();

      await c.send(_upload()..headers['Authorization'] = 'Bearer stale');

      expect(sent.single.headers['Authorization'], isNull);
    });

    test('returns a non-2xx answer without throwing', () async {
      respond = () => http.Response('{"detail":"Quota reached"}', 403);
      final c = client(token: fakeJwt(sub: 7));

      final res = await c.send(_upload());

      expect(res.statusCode, 403);
      expect(res.body, '{"detail":"Quota reached"}');
      expect(fired, 0);
    });

    test('a session-ended 401 fires onSessionEnded once', () async {
      respond = _sessionEnded;
      final c = client(token: fakeJwt(sub: 7));

      final res = await c.send(_upload());

      expect(res.statusCode, 401);
      expect(fired, 1);
    });

    test('a plain 401 or a 404 does not fire it', () async {
      final c = client(token: fakeJwt(sub: 7));
      for (final r in [_plain401, _notFound]) {
        respond = r;
        await c.send(_upload());
      }
      expect(fired, 0);
    });

    test('a 401 answering an older token does not fire it', () async {
      final answer = Completer<http.Response>();
      final c = ApiClient(
          baseUrl: _base, httpClient: MockClient((_) => answer.future))
        ..onSessionEnded = (() => fired++)
        ..setToken(fakeJwt(sub: 7));
      final pending = c.send(_upload());
      await Future<void>.delayed(Duration.zero);
      c.setToken(fakeJwt(sub: 8));
      answer.complete(_sessionEnded());

      expect((await pending).statusCode, 401);
      expect(fired, 0);
    });

    test('without a timeout, a slow answer still completes', () {
      fakeAsync((async) {
        final c = ApiClient(
            baseUrl: _base,
            httpClient: MockClient((_) async {
              await Future<void>.delayed(const Duration(minutes: 10));
              return http.Response('{}', 201);
            }))
          ..setToken(fakeJwt(sub: 7));
        http.Response? res;
        Object? error;
        c.send(_upload()).then<void>((r) => res = r,
            onError: (Object e) => error = e);

        async.elapse(const Duration(minutes: 11));

        expect(error, isNull);
        expect(res?.statusCode, 201);
      });
    });

    test('a timeout, when given, applies', () {
      fakeAsync((async) {
        final c = ApiClient(
            baseUrl: _base,
            httpClient: MockClient((_) async {
              await Future<void>.delayed(const Duration(minutes: 10));
              return http.Response('{}', 201);
            }));
        Object? error;
        c.send(_upload(), timeout: const Duration(seconds: 5)).then<void>(
            (_) {},
            onError: (Object e) => error = e);

        async.elapse(const Duration(minutes: 11));

        expect(error, isA<TimeoutException>());
      });
    });

    test('to a foreign URL fails an assert and sends nothing', () async {
      final c = client(token: fakeJwt(sub: 7));

      await expectLater(c.send(_upload('https://other.host/api/x')),
          throwsA(isA<AssertionError>()));
      expect(sent, isEmpty);
    });

    test("to a foreign URL fails an assert with baseUrl ''", () async {
      final c = client(baseUrl: '', token: fakeJwt(sub: 7));

      await expectLater(c.send(_upload('//other.host/api/x')),
          throwsA(isA<AssertionError>()));
      expect(sent, isEmpty);
    });
  });

  group('isOwnApiUrl', () {
    test('with a baseUrl', () {
      final c = client();
      expect(c.isOwnApiUrl(Uri.parse('$_base/api/memories/1')), isTrue);
      expect(c.isOwnApiUrl(Uri.parse('https://other.host/api/x')), isFalse);
      expect(c.isOwnApiUrl(Uri.parse('//other.host/api/x')), isFalse);
      expect(c.isOwnApiUrl(Uri.parse('http://api.test/api/x')), isFalse,
          reason: 'another scheme');
      expect(c.isOwnApiUrl(Uri.parse('https://api.test:8443/api/x')), isFalse,
          reason: 'another port');
      expect(c.isOwnApiUrl(Uri.parse('https://api.test.evil/api/x')), isFalse);
      expect(c.isOwnApiUrl(Uri.parse('/api/x')), isFalse,
          reason: 'a relative URL is not addressed to baseUrl');
    });

    test("with baseUrl '' (production web, same origin)", () {
      final c = client(baseUrl: '');
      expect(c.isOwnApiUrl(Uri.parse('/api/memories/1')), isTrue);
      expect(c.isOwnApiUrl(Uri.parse('https://other.host/api/x')), isFalse);
      expect(c.isOwnApiUrl(Uri.parse('//other.host/api/x')), isFalse);
    });

    test('with a local development baseUrl', () {
      final c = client(baseUrl: 'http://localhost:8000');
      expect(c.isOwnApiUrl(Uri.parse('http://localhost:8000/api/x')), isTrue);
      expect(c.isOwnApiUrl(Uri.parse('http://localhost:9000/api/x')), isFalse);
    });
  });

  group('authorization', () {
    test('returns the Bearer header and the token it carries', () {
      final token = fakeJwt(sub: 7);
      final auth = client(token: token).authorization();
      expect(auth.headers, {'Authorization': 'Bearer $token'});
      expect(auth.token, token);
    });

    test('returns nothing when signed out', () {
      final auth = client().authorization();
      expect(auth.headers, isEmpty);
      expect(auth.token, isNull);
    });
  });

  group('checkResponse', () {
    // Each case: the answer, and whether the client still holds the token it
    // was sent with. checkResponse must fire exactly when getRaw's own check
    // does.
    final cases = <String, (http.Response Function(), bool)>{
      'session-ended 401': (_sessionEnded, true),
      'plain 401': (_plain401, true),
      '404': (_notFound, true),
      'session-ended 401 on an older token': (_sessionEnded, false),
    };

    cases.forEach((name, c) {
      final (answer, stillHeld) = c;
      test('matches the built-in check: $name', () async {
        respond = answer;
        final builtIn = client(token: fakeJwt(sub: 7));
        final sentWith = builtIn.authorization().token;
        if (!stillHeld) builtIn.setToken(fakeJwt(sub: 8));
        // The built-in check, through getRaw, compares against the token the
        // request was sent with; replay that by sending with the old one.
        final viaGetRaw = ApiClient(
            baseUrl: _base, httpClient: MockClient((_) async => answer()))
          ..setToken(sentWith!);
        var builtInFired = 0;
        viaGetRaw.onSessionEnded = () => builtInFired++;
        final pending = viaGetRaw.getRaw('/api/x');
        if (!stillHeld) viaGetRaw.setToken(fakeJwt(sub: 8));
        await expectLater(pending, throwsA(isA<ApiException>()));

        final res = answer();
        builtIn.checkResponse(res.statusCode, res.headers, sentWith);

        expect(fired, builtInFired);
        expect(fired, name == 'session-ended 401' ? 1 : 0);
      });
    });

    test('does nothing for a request sent without a token', () {
      final c = client(token: fakeJwt(sub: 7));
      final res = _sessionEnded();
      c.checkResponse(res.statusCode, res.headers, null);
      expect(fired, 0);
    });
  });
}
