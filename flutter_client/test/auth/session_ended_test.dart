/// A request the server answers "your session has ended" signs the device out
/// — issue #693.
///
/// A password reset or change ends every session of the account. The server
/// says so with a 401 carrying `WWW-Authenticate: Bearer error="invalid_token"`;
/// any other 401 (Polarsteps refusing its own login, say) is an ordinary error.
library;

import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';

import '../helpers/signed_in.dart';

/// What the server sends when the token is expired, malformed or revoked.
http.Response _sessionEnded() => http.Response('{"detail":"Session expired"}', 401,
    headers: {'www-authenticate': 'Bearer error="invalid_token"'});

/// FastAPI's answer to a request with no token at all.
http.Response _noToken() => http.Response('{"detail":"Not authenticated"}', 401,
    headers: {'www-authenticate': 'Bearer'});

/// The Polarsteps import's 401: Polarsteps refused its own login.
http.Response _polarstepsRefused() =>
    http.Response('{"detail":"Polarsteps login failed"}', 401);

Map<String, dynamic> _userMap() => {
      'id': '7',
      'email': 'a@example.com',
      'display_name': 'A',
      'avatar_url': '',
      'auth_provider': 'local',
    };

/// Counts logouts. [clearLate] holds the token clearing back past an await,
/// so a second failure reaches the notifier while the first is signing out.
class _CountingAuthService extends AuthService {
  _CountingAuthService({this.clearLate = false});

  final bool clearLate;
  int logouts = 0;

  @override
  Future<void> logout() async {
    logouts++;
    if (clearLate) await Future<void>.delayed(Duration.zero);
    api.clearToken();
  }
}

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  group('ApiClient.onSessionEnded', () {
    late int fired;
    late http.Response Function() respond;

    ApiClient client({String? token}) {
      final c = ApiClient(
          httpClient: MockClient((_) async => respond()))
        ..onSessionEnded = () => fired++;
      if (token != null) c.setToken(token);
      return c;
    }

    setUp(() => fired = 0);

    test('fires on a session 401 and still throws', () async {
      respond = _sessionEnded;
      final c = client(token: fakeJwt(sub: 7));

      await expectLater(c.get('/api/projects'),
          throwsA(isA<ApiException>().having((e) => e.statusCode, 'status', 401)));
      expect(fired, 1);
    });

    test('fires for every request shape', () async {
      respond = _sessionEnded;
      final c = client(token: fakeJwt(sub: 7));
      final calls = <Future<Object?> Function()>[
        () => c.get('/x'),
        () => c.getBytes('/x'),
        () => c.post('/x', {}),
        () => c.put('/x', {}),
        () => c.patch('/x', {}),
        () => c.delete('/x'),
        () => c.getRaw('/x'),
        () => c.postRaw('/x', {}),
      ];
      for (final call in calls) {
        await expectLater(call(), throwsA(isA<ApiException>()));
      }
      expect(fired, calls.length);
    });

    test('does not fire for a 401 without the invalid_token challenge',
        () async {
      final c = client(token: fakeJwt(sub: 7));
      for (final r in [_noToken, _polarstepsRefused]) {
        respond = r;
        await expectLater(c.post('/api/polarsteps/import', {}),
            throwsA(isA<ApiException>()));
      }
      expect(fired, 0);
    });

    test('does not fire for a request sent without a token', () async {
      respond = _sessionEnded;
      final c = client();

      await expectLater(
          c.post('/api/auth/token', {}), throwsA(isA<ApiException>()));
      expect(fired, 0);
    });

    test('does not fire for a request sent with a token since replaced',
        () async {
      // Sent with the old token; the device stored a new one (a sign-in, or
      // change-password's) before the answer came back.
      final answer = Completer<http.Response>();
      final c = ApiClient(httpClient: MockClient((_) => answer.future))
        ..onSessionEnded = (() => fired++)
        ..setToken(fakeJwt(sub: 7));
      final pending = c.get('/api/projects');
      await Future<void>.delayed(Duration.zero);
      c.setToken(fakeJwt(sub: 8));
      answer.complete(_sessionEnded());

      await expectLater(pending, throwsA(isA<ApiException>()));
      expect(fired, 0);
    });

    test('does not fire for other errors', () async {
      respond = () => http.Response('{"detail":"Forbidden"}', 403,
          headers: {'www-authenticate': 'Bearer error="invalid_token"'});
      final c = client(token: fakeJwt(sub: 7));

      await expectLater(c.get('/x'), throwsA(isA<ApiException>()));
      expect(fired, 0);
    });
  });

  group('AuthNotifier on a session 401', () {
    late http.Response Function() respond;

    AuthNotifier signedIn(AuthService service) {
      signInAs(7, httpClient: MockClient((_) async => respond()));
      return AuthNotifier(service)..updateUser(_userMap());
    }

    test('signs the device out', () async {
      respond = _sessionEnded;
      final service = _CountingAuthService();
      final auth = signedIn(service);

      await expectLater(api.get('/api/projects'), throwsA(isA<ApiException>()));
      await pumpEventQueue();

      expect(auth.user, isNull);
      expect(api.isAuthenticated, isFalse);
      expect(service.logouts, 1);
    });

    test('ends the stored session too', () async {
      respond = _sessionEnded;
      final auth = signedIn(AuthService());
      await AuthService().persistToken(api.rawSessionToken!);

      await expectLater(api.get('/api/projects'), throwsA(isA<ApiException>()));
      await pumpEventQueue();

      expect(auth.user, isNull);
      expect(await AuthService().restoreSession(), isFalse);
    });

    test('stays signed in on a Polarsteps 401', () async {
      respond = _polarstepsRefused;
      final service = _CountingAuthService();
      final auth = signedIn(service);

      await expectLater(
          api.post('/api/polarsteps/import', {}), throwsA(isA<ApiException>()));
      await pumpEventQueue();

      expect(auth.user, isNotNull);
      expect(api.isAuthenticated, isTrue);
      expect(service.logouts, 0);
    });

    for (final clearLate in [false, true]) {
      test(
          'several failing together sign out once'
          '${clearLate ? ' (token cleared after an await)' : ''}', () async {
        // All three are sent with the token before any answer comes back.
        final answers = List.generate(3, (_) => Completer<http.Response>());
        var sent = 0;
        signInAs(7,
            httpClient: MockClient((_) => answers[sent++].future));
        final service = _CountingAuthService(clearLate: clearLate);
        var notified = 0;
        final auth = AuthNotifier(service)
          ..updateUser(_userMap())
          ..addListener(() => notified++);

        final pending = [for (var i = 0; i < 3; i++) api.get('/api/x$i')];
        await Future<void>.delayed(Duration.zero);
        expect(sent, 3);
        for (final a in answers) {
          a.complete(_sessionEnded());
        }
        for (final p in pending) {
          await expectLater(p, throwsA(isA<ApiException>()));
        }
        await pumpEventQueue();

        expect(auth.user, isNull);
        expect(service.logouts, 1);
        expect(notified, 1);
      });
    }

    test('dispose stops listening', () async {
      respond = _sessionEnded;
      final service = _CountingAuthService();
      final auth = signedIn(service);
      auth.dispose();

      expect(api.onSessionEnded, isNull);
      await expectLater(api.get('/api/projects'), throwsA(isA<ApiException>()));
      await pumpEventQueue();
      expect(service.logouts, 0);
    });

    test("dispose leaves a newer notifier's handler in place", () async {
      respond = _sessionEnded;
      final older = signedIn(_CountingAuthService());
      final service = _CountingAuthService();
      final newer = AuthNotifier(service)..updateUser(_userMap());
      older.dispose();

      await expectLater(api.get('/api/projects'), throwsA(isA<ApiException>()));
      await pumpEventQueue();
      expect(newer.user, isNull);
      expect(service.logouts, 1);
    });
  });
}
