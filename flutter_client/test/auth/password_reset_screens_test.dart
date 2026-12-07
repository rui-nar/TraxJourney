// Self-service password reset (issue #693): the "Forgot password?" link on the
// login screen, the screen that asks for a link, and the screen the emailed
// link opens. Requests go through the real AuthService and ApiClient against a
// mocked server, so "stores the token" means the client really holds it.
//
// The forgot screen must not reveal whether an address is registered, so every
// 200 gets the same confirmation. The reset link is opened from an inbox,
// signed in or not, so the router must let it through both ways.

import 'dart:convert';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/auth/forgot_password_screen.dart';
import 'package:traxjourney_client/src/auth/login_screen.dart';
import 'package:traxjourney_client/src/auth/reset_password_screen.dart';
import 'package:traxjourney_client/src/core/app_router.dart';
import 'package:traxjourney_client/src/core/onboarding_notifier.dart';
import 'package:traxjourney_client/src/crypto/encryption.dart';
import 'package:traxjourney_client/src/settings/theme_notifier.dart';

import '../helpers/signed_in.dart';

const _deadLinkMessage =
    'This reset link is invalid or has expired. Ask for a new one.';

http.Response _json(int status, Object body) => http.Response(
      jsonEncode(body),
      status,
      headers: {'content-type': 'application/json'},
    );

Map<String, dynamic> _user(String id, String email) => {
      'id': id,
      'email': email,
      'display_name': 'Someone',
      'avatar_url': '',
      'auth_provider': 'local',
    };

Future<void> _frames(WidgetTester tester) async {
  for (var i = 0; i < 8; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  late ApiClient savedApi;
  late List<http.Request> sent;
  late http.Response Function(http.Request) respond;

  setUpAll(() {
    // A completed reset unlocks encryption, and the encryption singleton
    // keeps the ApiClient it is first built with. Build it now on one that
    // answers, so its calls stay out of [sent].
    final saved = api;
    api = ApiClient(
        httpClient: MockClient((_) async => http.Response('{}', 200)));
    expect(encryption.isUnlocked, isFalse);
    api = saved;
  });

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    FlutterSecureStorage.setMockInitialValues({});
    savedApi = api;
    sent = [];
    respond = (_) => _json(200, {'ok': true});
    api = ApiClient(httpClient: MockClient((req) async {
      sent.add(req);
      return respond(req);
    }));
  });
  tearDown(() => api = savedApi);

  /// The app's real router, so the guard and the routes are both exercised.
  Future<GoRouter> pumpApp(WidgetTester tester, AuthNotifier auth) async {
    late GoRouter router;
    await tester.pumpWidget(
      MultiProvider(
        providers: [
          ChangeNotifierProvider<AuthNotifier>.value(value: auth),
          ChangeNotifierProvider<OnboardingNotifier>(
              create: (_) => OnboardingNotifier(true)),
          ChangeNotifierProvider<ThemeNotifier>(create: (_) => ThemeNotifier()),
        ],
        child: Builder(builder: (context) {
          router = buildRouter(context);
          return MaterialApp.router(routerConfig: router);
        }),
      ),
    );
    await tester.pump();
    return router;
  }

  /// The reset screen alone, with stand-ins for where it leads.
  Future<GoRouter> pumpResetScreen(
      WidgetTester tester, AuthNotifier auth) async {
    final router = GoRouter(
      initialLocation: '/reset-password/tok-1',
      routes: [
        GoRoute(
          path: '/reset-password/:token',
          builder: (_, state) =>
              ResetPasswordScreen(token: state.pathParameters['token']!),
        ),
        GoRoute(
            path: '/projects',
            builder: (_, _) => const Scaffold(body: Text('trips'))),
        GoRoute(
            path: '/forgot-password',
            builder: (_, _) => const Scaffold(body: Text('forgot'))),
      ],
    );
    await tester.pumpWidget(ChangeNotifierProvider<AuthNotifier>.value(
      value: auth,
      child: MaterialApp.router(routerConfig: router),
    ));
    await tester.pump();
    return router;
  }

  Future<void> fillAndSubmit(
      WidgetTester tester, String next, String confirm) async {
    await tester.enterText(
        find.widgetWithText(TextField, 'New password'), next);
    await tester.enterText(
        find.widgetWithText(TextField, 'Confirm new password'), confirm);
    await tester.tap(find.text('Set password'));
    await _frames(tester);
  }

  group('login screen', () {
    testWidgets('links to the forgot screen and carries the address across',
        (tester) async {
      final router = await pumpApp(tester, AuthNotifier(AuthService()));
      router.go('/login');
      await _frames(tester);
      expect(find.byType(LoginScreen), findsOneWidget);

      await tester.enterText(
          find.widgetWithText(TextFormField, 'Email or username'),
          '  alice@example.com ');
      await tester.tap(find.text('Forgot password?'));
      await _frames(tester);

      expect(find.byType(ForgotPasswordScreen), findsOneWidget);
      expect(router.routerDelegate.currentConfiguration.uri.toString(),
          '/forgot-password',
          reason: 'the address must stay out of the URL');
      final field = tester.widget<TextField>(find.byType(TextField));
      expect(field.controller!.text, 'alice@example.com');
    });

    testWidgets('an empty address field opens the forgot screen empty',
        (tester) async {
      final router = await pumpApp(tester, AuthNotifier(AuthService()));
      router.go('/login');
      await _frames(tester);

      await tester.tap(find.text('Forgot password?'));
      await _frames(tester);

      final field = tester.widget<TextField>(find.byType(TextField));
      expect(field.controller!.text, isEmpty);
    });
  });

  group('forgot screen', () {
    Future<void> ask(WidgetTester tester, String email) async {
      await tester.pumpWidget(MaterialApp(
          home: ForgotPasswordScreen(key: UniqueKey(), initialEmail: email)));
      await tester.tap(find.text('Send reset link'));
      await _frames(tester);
    }

    // Two 200s the server could give for a registered and an unregistered
    // address: the screen must not tell them apart.
    for (final (label, body) in [
      ('registered', {'ok': true}),
      ('unknown', <String, dynamic>{}),
    ]) {
      testWidgets('shows the same confirmation for a 200 ($label)',
          (tester) async {
        respond = (_) => _json(200, body);
        await ask(tester, '$label@example.com');

        expect(find.text(kForgotPasswordSentMessage), findsOneWidget);
        expect(find.text('Send reset link'), findsNothing);
        final req = sent.single;
        expect(req.url.path, '/api/auth/forgot-password');
        expect(jsonDecode(req.body), {'email': '$label@example.com'});
      });
    }

    testWidgets('a network error shows the error, not the confirmation',
        (tester) async {
      respond = (_) => throw http.ClientException('Connection refused');
      await ask(tester, 'alice@example.com');

      expect(find.text(kForgotPasswordSentMessage), findsNothing);
      expect(find.textContaining('Connection refused'), findsOneWidget);
      expect(find.text('Send reset link'), findsOneWidget);
    });

    testWidgets('a server error shows its message, not the confirmation',
        (tester) async {
      respond = (_) => _json(422, {'detail': 'String should have at most 320 characters'});
      await ask(tester, 'alice@example.com');

      expect(find.text(kForgotPasswordSentMessage), findsNothing);
      expect(find.text('String should have at most 320 characters'),
          findsOneWidget);
    });

    testWidgets('an empty address sends nothing', (tester) async {
      await ask(tester, '   ');

      expect(sent, isEmpty);
      expect(find.text('Enter your e-mail address.'), findsOneWidget);
    });
  });

  group('reset screen', () {
    testWidgets('rejects a mismatched confirmation without asking the server',
        (tester) async {
      await pumpResetScreen(tester, AuthNotifier(AuthService()));

      await fillAndSubmit(tester, 'new-secret', 'new-secreT');

      expect(find.text('New passwords do not match.'), findsOneWidget);
      expect(sent, isEmpty);
    });

    testWidgets('rejects an empty password without asking the server',
        (tester) async {
      await pumpResetScreen(tester, AuthNotifier(AuthService()));

      await fillAndSubmit(tester, '', '');

      expect(find.text('Fill in all fields.'), findsOneWidget);
      expect(sent, isEmpty);
    });

    testWidgets('stores the returned token and opens the trips on success',
        (tester) async {
      final token = fakeJwt(sub: 42);
      respond = (_) => _json(200, {
            'access_token': token,
            'token_type': 'bearer',
            'user': _user('42', 'alice@example.com'),
          });
      final auth = AuthNotifier(AuthService());
      final router = await pumpResetScreen(tester, auth);

      await fillAndSubmit(tester, 'new-secret', 'new-secret');

      final req = sent.single;
      expect(req.url.path, '/api/auth/reset-password');
      expect(jsonDecode(req.body),
          {'token': 'tok-1', 'new_password': 'new-secret'});
      expect(api.rawSessionToken, token);
      final prefs = await SharedPreferences.getInstance();
      expect(prefs.getString('traxjourney_jwt'), token);
      expect(auth.user?.id, '42');
      expect(router.routerDelegate.currentConfiguration.uri.path, '/projects');
      expect(find.text('trips'), findsOneWidget);
    });

    testWidgets('a signed-in device switches to the account that was reset',
        (tester) async {
      signInAs(7, httpClient: MockClient((req) async {
        sent.add(req);
        return respond(req);
      }));
      final auth = AuthNotifier(AuthService())
        ..updateUser(_user('7', 'bob@example.com'));
      final token = fakeJwt(sub: 42);
      respond = (_) => _json(200, {
            'access_token': token,
            'token_type': 'bearer',
            'user': _user('42', 'alice@example.com'),
          });
      await pumpResetScreen(tester, auth);

      await fillAndSubmit(tester, 'new-secret', 'new-secret');

      expect(api.rawSessionToken, token);
      expect(auth.user?.id, '42');
      expect(find.text('trips'), findsOneWidget);
    });

    testWidgets('a dead link shows the message and offers a new one',
        (tester) async {
      respond = (_) => _json(404, {'detail': _deadLinkMessage});
      final auth = AuthNotifier(AuthService());
      final router = await pumpResetScreen(tester, auth);

      await fillAndSubmit(tester, 'new-secret', 'new-secret');

      expect(find.text(_deadLinkMessage), findsOneWidget);
      expect(api.rawSessionToken, isNull);
      expect(auth.user, isNull);

      await tester.tap(find.text('Ask for a new link'));
      await _frames(tester);
      expect(router.routerDelegate.currentConfiguration.uri.path,
          '/forgot-password');
    });

    testWidgets('a dead link leaves a signed-in session alone',
        (tester) async {
      final before = fakeJwt(sub: 7);
      api.setToken(before);
      final auth = AuthNotifier(AuthService())
        ..updateUser(_user('7', 'bob@example.com'));
      respond = (_) => _json(404, {'detail': _deadLinkMessage});
      await pumpResetScreen(tester, auth);

      await fillAndSubmit(tester, 'new-secret', 'new-secret');

      expect(find.text(_deadLinkMessage), findsOneWidget);
      expect(api.rawSessionToken, before);
      expect(auth.user?.id, '7');
    });
  });

  group('router', () {
    final signedIn = _user('7', 'bob@example.com');

    for (final loggedIn in [false, true]) {
      final who = loggedIn ? 'with' : 'without';

      test('lets /reset-password/x through $who a session', () async {
        final auth = AuthNotifier(AuthService());
        if (loggedIn) auth.updateUser(signedIn);
        expect(await authRedirectTarget(auth, Uri.parse('/reset-password/x')),
            isNull);
      });

      test('lets /forgot-password through $who a session', () async {
        final auth = AuthNotifier(AuthService());
        if (loggedIn) auth.updateUser(signedIn);
        expect(await authRedirectTarget(auth, Uri.parse('/forgot-password')),
            isNull);
      });

      testWidgets('opens the reset screen $who a session', (tester) async {
        // Signed in only once the link is open: a session from the start
        // would land the app on the trips screen first, which needs the
        // whole app's providers. Signing in re-runs the guard all the same.
        final auth = AuthNotifier(AuthService());
        final router = await pumpApp(tester, auth);

        router.go('/reset-password/x');
        await _frames(tester);
        if (loggedIn) {
          auth.updateUser(signedIn);
          await _frames(tester);
        }

        expect(find.byType(ResetPasswordScreen), findsOneWidget);
        expect(router.routerDelegate.currentConfiguration.uri.path,
            '/reset-password/x');
      });
    }
  });
}
