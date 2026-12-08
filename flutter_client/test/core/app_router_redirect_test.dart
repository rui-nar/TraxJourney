// Tests for the bare-root (`/`) redirect target used by app_router.dart's
// `redirect` callback (issue #93): a logged-in user hitting `/` should land
// on their last-opened project instead of /projects, when one is recorded.
//
// The `/`-specific decision app_router.dart's redirect defers to —
// rootRedirectTarget() in last_opened_project.dart — is tested directly here
// in isolation. The `/app` route group below additionally exercises a real
// GoRouter end-to-end (see its own comment for why it doesn't import
// app_router.dart / buildRouter() itself).

import 'dart:async' show Completer, unawaited;
import 'dart:math' show Random;

import 'package:flutter/foundation.dart' show debugDefaultTargetPlatformOverride;
import 'package:material_ui/material_ui.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/auth/welcome_screen.dart';
import 'package:traxjourney_client/src/core/app_router.dart';
import 'package:traxjourney_client/src/core/last_opened_project.dart';
import 'package:traxjourney_client/src/core/onboarding_notifier.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/app_screen.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/projects_notifier.dart';
import 'package:traxjourney_client/src/projects/projects_screen.dart';
import 'package:traxjourney_client/src/projects/projects_service.dart';
import 'package:traxjourney_client/src/crypto/device_key_store.dart';
import 'package:traxjourney_client/src/settings/settings_screen.dart';
import 'package:traxjourney_client/src/settings/settings_service.dart';
import 'package:traxjourney_client/src/settings/strava_connect_flow.dart';
import 'package:traxjourney_client/src/settings/strava_return_screen.dart';
import 'package:traxjourney_client/src/settings/theme_notifier.dart';

AuthNotifier _loggedInAuth(String userId) {
  final auth = AuthNotifier(AuthService());
  auth.updateUser({
    'id': userId,
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  return auth;
}

/// A session restore that never finishes: the notifier stays in isLoading.
class _NeverRestoringAuthService extends AuthService {
  @override
  Future<bool> restoreSession() => Completer<bool>().future;
}

// Stands in for the real ProjectService so AppScreen's initState (it kicks
// off ProjectNotifier.load() via a postFrameCallback) never hits a real,
// unmocked api.get() call.
class _FakeProjectService extends ProjectService {
  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async => {
        // The server names the trip; a URL-built ref has only its id (#681).
        'name': ref.id,
        'activities': <dynamic>[],
        'items': <dynamic>[],
        'people': <dynamic>[],
        'groups': <dynamic>[],
      };

  @override
  Future<Map<String, dynamic>> getLowResGeo(ProjectRef ref) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> getGeo(ProjectRef ref, {bool bypassCache = false}) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  // load() unconditionally kicks off a background elevation-data fetch via
  // getDetails() (not gated by loadOwnerExtras) — override it too so nothing
  // falls through to a real, unmocked api.get() call (see
  // project_stats_screen_test.dart for the same precedent).
  @override
  Future<Map<String, dynamic>> getDetails(ProjectRef ref, {bool bypassCache = false}) async =>
      getDetailsMeta(ref);
}

/// Skips owner-only network calls (sync meta / share info) that
/// _FakeProjectService doesn't stub — irrelevant to this test.
class _TestProjectNotifier extends ProjectNotifier {
  _TestProjectNotifier(super.service);
  @override
  bool get loadOwnerExtras => false;
}

class _MemKv implements SecureKvStore {
  final Map<String, String> data = {};
  @override
  Future<String?> read(String key) async => data[key];
  @override
  Future<void> write(String key, String value) async => data[key] = value;
  @override
  Future<void> delete(String key) async => data.remove(key);
}

/// Records the code and state a Strava connect is completed with.
class _FakeStravaService extends SettingsService {
  final completes = <({String code, String state})>[];

  @override
  Future<String> startStravaConnect(String challenge, String returnTo) async =>
      'https://www.strava.com/oauth/authorize';

  @override
  Future<void> completeStravaConnect({
    required String code,
    required String state,
    required String verifier,
  }) async =>
      completes.add((code: code, state: state));
}

/// The URI the server's OAuth callback sends an app-started Strava connect
/// back to (docs/plans/STRAVA_CONNECT_BINDING_PLAN.md, D4).
const _stravaReturn =
    'traxjourney://app/strava-return?strava=code&code=the-code&state=the-state';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  // The full auth-guard decision — authRedirectTarget() — is what
  // app_router.dart's redirect callback delegates to; tested directly here
  // (same approach as rootRedirectTarget below). Issue #106: a /join/{token}
  // invite deep link must survive the login round-trip via return_to.
  group('authRedirectTarget — /join invite deep links (issue #106)', () {
    test('unauthenticated /join/{token} redirects to /login with the invite '
        'URL as return_to', () async {
      final auth = AuthNotifier(AuthService()); // no user, not loading

      final target =
          await authRedirectTarget(auth, Uri.parse('/join/tok123'));

      expect(target, '/login?return_to=%2Fjoin%2Ftok123');
    });

    test('after login, /login?return_to=/join/{token} resolves back to the '
        'invite URL', () async {
      final auth = _loggedInAuth('user-1');

      final target = await authRedirectTarget(
          auth, Uri.parse('/login?return_to=%2Fjoin%2Ftok123'));

      expect(target, '/join/tok123');
    });

    test('logged-in /join/{token} passes through (no redirect)', () async {
      final auth = _loggedInAuth('user-1');

      final target =
          await authRedirectTarget(auth, Uri.parse('/join/tok123'));

      expect(target, isNull);
    });

    test('return_to is ignored unless it is a relative path', () async {
      final auth = _loggedInAuth('user-1');

      final target = await authRedirectTarget(
          auth, Uri.parse('/login?return_to=https%3A%2F%2Fevil.example'));

      expect(target, '/projects');
    });

    test('scheme-relative return_to (//host) is ignored too', () async {
      final auth = _loggedInAuth('user-1');

      final target = await authRedirectTarget(
          auth, Uri.parse('/login?return_to=%2F%2Fevil.example'));

      expect(target, '/projects');
    });

    test('other protected routes still redirect unauthenticated users to /',
        () async {
      final auth = AuthNotifier(AuthService());

      expect(await authRedirectTarget(auth, Uri.parse('/projects')), '/');
      // Share links stay public.
      expect(await authRedirectTarget(auth, Uri.parse('/share/tok')), isNull);
    });
  });

  // Android launch UX: bare root skips the marketing WelcomeScreen (its
  // "Sign in" button sits under the status bar there) on a native mobile
  // build, going to onboarding on first launch and straight to login after.
  // Web/desktop keep the marketing page unconditionally.
  group('authRedirectTarget — native-mobile root entry point', () {
    setUp(() => debugDefaultTargetPlatformOverride = TargetPlatform.android);
    tearDown(() => debugDefaultTargetPlatformOverride = null);

    test('unauthenticated + onboarding not yet seen goes to /onboarding',
        () async {
      final auth = AuthNotifier(AuthService());

      final target = await authRedirectTarget(auth, Uri.parse('/'),
          hasSeenOnboarding: false);

      expect(target, '/onboarding');
    });

    test('unauthenticated + onboarding already seen goes straight to /login',
        () async {
      final auth = AuthNotifier(AuthService());

      final target = await authRedirectTarget(auth, Uri.parse('/'),
          hasSeenOnboarding: true);

      expect(target, '/login');
    });

    test('logged-in users are unaffected (fall through to the usual root '
        'redirect)', () async {
      final auth = _loggedInAuth('user-1');

      final target = await authRedirectTarget(auth, Uri.parse('/'),
          hasSeenOnboarding: false);

      expect(target, isNot('/onboarding'));
      expect(target, isNot('/login'));
    });

    test('/onboarding itself stays public for an unauthenticated visitor',
        () async {
      final auth = AuthNotifier(AuthService());

      final target = await authRedirectTarget(auth, Uri.parse('/onboarding'),
          hasSeenOnboarding: false);

      expect(target, isNull);
    });

    test('on web, root keeps showing the marketing page regardless of '
        'onboarding state', () async {
      debugDefaultTargetPlatformOverride = null; // kIsWeb is what matters
      // flutter_test always runs on the VM (kIsWeb == false), so this proves
      // the non-mobile branch is reachable rather than simulating a browser —
      // the desktop/`TargetPlatform.linux` case below covers the same path.
      debugDefaultTargetPlatformOverride = TargetPlatform.linux;
      final auth = AuthNotifier(AuthService());

      final target = await authRedirectTarget(auth, Uri.parse('/'),
          hasSeenOnboarding: false);

      expect(target, isNull);
    });
  });

  // /start (docs/plans/CRAWLABLE_HOME_PLAN.md, Decision 5): the signed-in
  // entry from the public home page; never a public page itself.
  group('authRedirectTarget — /start', () {
    test('signed in with a last-opened trip goes where / goes', () async {
      final auth = _loggedInAuth('user-1');
      await saveLastOpenedProject(auth.user!.id,
          const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));

      final target = await authRedirectTarget(auth, Uri.parse('/start'));

      expect(target, '/view?trip=Trip+A');
    });

    test('signed in without a last-opened trip goes to /projects', () async {
      final auth = _loggedInAuth('user-1');

      final target = await authRedirectTarget(auth, Uri.parse('/start'));

      expect(target, '/projects');
    });

    test('signed out goes to /login', () async {
      final auth = AuthNotifier(AuthService());

      final target = await authRedirectTarget(auth, Uri.parse('/start'));

      expect(target, '/login');
    });

    test('while auth is loading, no redirect', () async {
      final auth = AuthNotifier(_NeverRestoringAuthService());
      unawaited(auth.init());
      expect(auth.isLoading, isTrue);

      final target = await authRedirectTarget(auth, Uri.parse('/start'));

      expect(target, isNull);
    });

    test('/app?trip=<id> for a signed-in user is not redirected', () async {
      final auth = _loggedInAuth('user-1');

      final target =
          await authRedirectTarget(auth, Uri.parse('/app?trip=abc123'));

      expect(target, isNull);
    });
  });

  test(
      'resolves to /view?trip=<trip_id> when a last-opened project pref is set',
      () async {
    final auth = _loggedInAuth('user-1');
    await saveLastOpenedProject(auth.user!.id, const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));

    final target = await rootRedirectTarget(auth.user?.id);

    expect(target, '/view?trip=Trip+A');
  });

  test('resolves to /projects when no last-opened project pref is set',
      () async {
    final auth = _loggedInAuth('user-1');

    final target = await rootRedirectTarget(auth.user?.id);

    expect(target, '/projects');
  });

  test('resolves to /projects for a different user than the one who saved',
      () async {
    final saver = _loggedInAuth('user-1');
    await saveLastOpenedProject(saver.user!.id, const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    final otherUser = _loggedInAuth('user-2');

    final target = await rootRedirectTarget(otherUser.user?.id);

    expect(target, '/projects');
  });

  // Regression for the Android "website flash" bug: the `/` route's redirect
  // is async, so between the splash disappearing (auth.isRestoring flips
  // false) and the redirect actually landing on /login, the router is
  // briefly still parked on `/` and its builder runs. On native mobile that
  // builder must never construct the marketing WelcomeScreen — see the
  // `isNativeMobile` branch in app_router.dart's `/` GoRoute.
  testWidgets(
      'native mobile: WelcomeScreen never mounts at "/", even mid-redirect',
      (tester) async {
    debugDefaultTargetPlatformOverride = TargetPlatform.android;
    // Reset synchronously before this function returns rather than via
    // addTearDown: flutter_test's post-test invariant check (which asserts
    // this is back to null) runs before package:test flushes addTearDown
    // callbacks, so an addTearDown reset lands one beat too late and trips
    // "The value of a foundation debug variable was changed by the test."
    try {
      final auth = AuthNotifier(AuthService());

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthNotifier>.value(value: auth),
            ChangeNotifierProvider<OnboardingNotifier>(
                create: (_) => OnboardingNotifier(true)),
            ChangeNotifierProvider<ThemeNotifier>(
                create: (_) => ThemeNotifier()),
          ],
          child: Builder(
            builder: (context) {
              final router = buildRouter(context);
              return MaterialApp.router(routerConfig: router);
            },
          ),
        ),
      );

      // Mirrors main.dart's `..init()` cascade: kicks off session restore
      // (isLoading/isRestoring true, so the redirect defers and `/` builds)
      // and lets it settle (isLoading/isRestoring flip false, triggering the
      // redirect's async re-evaluation) — WelcomeScreen must not appear at
      // any point in between.
      unawaited(auth.init());
      await tester.pump();
      expect(find.byType(WelcomeScreen), findsNothing);

      await tester.pumpAndSettle();
      expect(find.byType(WelcomeScreen), findsNothing);
    } finally {
      debugDefaultTargetPlatformOverride = null;
    }
  });

  // `app_screen.dart` used to import `dart:html` directly, which made it (and
  // anything that imports it, including app_router.dart's `/app` route)
  // uncompilable under flutter_test's default VM platform. That's now fixed
  // by extracting the browser-download call into a conditional-import pair
  // (see app_screen.dart / download_web.dart / download_stub.dart). This
  // proves the fix: a real GoRouter's `/app` route builder — using the exact
  // same builder body as app_router.dart's `/app` GoRoute — resolves to a
  // mounted AppScreen with no compile/platform error.
  //
  // Historically this group did NOT import app_router.dart / call
  // buildRouter() itself: `lib/src/settings/settings_screen.dart` (reachable
  // from buildRouter() via its `/settings` route) unconditionally imported
  // `dart:js_interop` / `package:web` for a Strava OAuth popup flow
  // (`window.open` + a `postMessage` listener stored as a `JSFunction` state
  // field) — a second, separate VM-compile blocker (issue #99) the original
  // dart:html investigation didn't catch. That's now fixed too (the popup +
  // postMessage handshake moved into a conditional-import pair,
  // strava_oauth_popup_stub.dart / strava_oauth_popup_web.dart), so
  // buildRouter() itself is exercised end-to-end below in the
  // "buildRouter() end-to-end" group.
  group('/app route (GoRouter, mirroring app_router.dart)', () {
    testWidgets('/app?trip=<trip_id> resolves to a mounted AppScreen',
        (tester) async {
      final auth = _loggedInAuth('user-1');
      final router = GoRouter(
        initialLocation: '/app?trip=${Uri.encodeComponent('Trip A')}',
        routes: [
          GoRoute(
            path: '/app',
            builder: (context, state) {
              final tripId = state.uri.queryParameters['trip'] ?? '';
              return AppScreen(tripId: tripId);
            },
          ),
        ],
      );

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthNotifier>.value(value: auth),
            ChangeNotifierProvider<ProjectNotifier>(
                create: (_) => _TestProjectNotifier(_FakeProjectService())),
          ],
          child: MaterialApp.router(routerConfig: router),
        ),
      );
      // Deliberately not pumpAndSettle(): AppScreen mounts a real map (tile
      // fetches, animation controllers) that never fully quiesces under
      // flutter_test. A couple of plain pumps is enough to mount the route
      // and run its first postFrameCallback.
      await tester.pump();
      await tester.pump();

      expect(find.byType(AppScreen), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });

  // Proves issue #99 is closed: the real buildRouter() from app_router.dart
  // — including its `/settings` route, which used to drag in
  // settings_screen.dart's unconditional dart:js_interop/package:web imports
  // — now compiles and mounts under flutter_test's VM platform, for both the
  // `/app` and `/settings` routes.
  group('buildRouter() end-to-end (real router)', () {
    testWidgets('/app and /settings both mount with no compile/platform error',
        (tester) async {
      final auth = _loggedInAuth('user-1');
      late GoRouter router;

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthNotifier>.value(value: auth),
            ChangeNotifierProvider<OnboardingNotifier>(
                create: (_) => OnboardingNotifier(true)),
            ChangeNotifierProvider<ProjectNotifier>(
                create: (_) => _TestProjectNotifier(_FakeProjectService())),
            ChangeNotifierProvider<ThemeNotifier>(
                create: (_) => ThemeNotifier()),
            // No last-opened-project pref is saved for this user, so the
            // initial `/` redirect (rootRedirectTarget) lands on /projects
            // before we navigate away below — ProjectsScreen needs a
            // ProjectsNotifier in the tree to mount. Its .load() is never
            // triggered here (that's normally wired via a
            // ChangeNotifierProxyProvider in main.dart, not present in this
            // test), so ProjectsService.list() is never actually called.
            ChangeNotifierProvider<ProjectsNotifier>(
                create: (_) => ProjectsNotifier(ProjectsService())),
          ],
          child: Builder(
            builder: (context) {
              router = buildRouter(context);
              return MaterialApp.router(routerConfig: router);
            },
          ),
        ),
      );
      // Let the initial `/` redirect (rootRedirectTarget) settle.
      await tester.pump();
      await tester.pump();

      router.go('/app?trip=${Uri.encodeComponent('Trip A')}');
      // Deliberately not pumpAndSettle(): AppScreen mounts a real map (tile
      // fetches, animation controllers) that never fully quiesces under
      // flutter_test — same reasoning as the /app group above. Unlike that
      // group (whose initialLocation is /app with nothing to transition
      // from), this navigates away from the /projects page the initial `/`
      // redirect landed on, so it's a real push transition — pump with a
      // duration a few times so it progresses far enough to mount the page.
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.byType(AppScreen), findsOneWidget);
      expect(tester.takeException(), isNull);

      router.go('/settings');
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));
      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });

  // Android hands the custom-scheme intent URI to the engine whole
  // (FlutterActivityAndFragmentDelegate.maybeGetInitialRouteFromIntent returns
  // `data.toString()`): as the platform's default route on a cold start, and
  // as a pushed route when the app is already running. go_router keeps the
  // scheme and host on the URI and matches on its path, `/strava-return`
  // (docs/plans/STRAVA_CONNECT_BINDING_PLAN.md, D4 and U3).
  group('Strava return (traxjourney://app/strava-return)', () {
    final realReturnStore = stravaReturnStore;
    setUp(() => stravaReturnStore = _MemKv());
    tearDown(() => stravaReturnStore = realReturnStore);

    test('a signed-in user stays on it', () async {
      final auth = _loggedInAuth('user-1');

      expect(await authRedirectTarget(auth, Uri.parse(_stravaReturn)), isNull);
    });

    test('a signed-out user goes to login, without a return_to', () async {
      final auth = AuthNotifier(AuthService());

      expect(
          await authRedirectTarget(auth, Uri.parse(_stravaReturn)), '/login');
    });

    late _FakeStravaService service;

    Future<void> pumpRealRouter(WidgetTester tester, AuthNotifier auth) async {
      service = _FakeStravaService();
      final flow = StravaConnectFlow(
          api: service, store: _MemKv(), random: Random(5));
      stravaConnect = flow;
      await flow.start(app: true);

      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthNotifier>.value(value: auth),
            ChangeNotifierProvider<OnboardingNotifier>(
                create: (_) => OnboardingNotifier(true)),
            ChangeNotifierProvider<ProjectNotifier>(
                create: (_) => _TestProjectNotifier(_FakeProjectService())),
            ChangeNotifierProvider<ThemeNotifier>(
                create: (_) => ThemeNotifier()),
            ChangeNotifierProvider<ProjectsNotifier>(
                create: (_) => ProjectsNotifier(ProjectsService())),
          ],
          child: Builder(
            builder: (context) =>
                MaterialApp.router(routerConfig: buildRouter(context)),
          ),
        ),
      );
    }

    Future<void> pumpFrames(WidgetTester tester) async {
      for (var i = 0; i < 4; i++) {
        await tester.pump(const Duration(milliseconds: 50));
      }
    }

    testWidgets(
        'cold start: the launch URI reaches the return screen with its query',
        (tester) async {
      tester.platformDispatcher.defaultRouteNameTestValue = _stravaReturn;
      addTearDown(tester.platformDispatcher.clearDefaultRouteNameTestValue);

      await pumpRealRouter(tester, _loggedInAuth('user-1'));
      await tester.pump();
      expect(find.byType(StravaReturnScreen), findsOneWidget);

      await pumpFrames(tester);
      expect(service.completes, [(code: 'the-code', state: 'the-state')]);
      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('app already running: a pushed URI reaches the return screen',
        (tester) async {
      await pumpRealRouter(tester, _loggedInAuth('user-1'));
      await pumpFrames(tester);
      expect(find.byType(StravaReturnScreen), findsNothing);

      // What the engine sends for a new intent (NavigationChannel).
      await tester.binding.defaultBinaryMessenger.handlePlatformMessage(
        SystemChannels.navigation.name,
        SystemChannels.navigation.codec.encodeMethodCall(MethodCall(
            'pushRouteInformation',
            <String, dynamic>{'location': _stravaReturn, 'state': null})),
        (_) {},
      );
      await pumpFrames(tester);
      expect(service.completes, [(code: 'the-code', state: 'the-state')]);
      expect(find.byType(SettingsScreen), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });

  // #681 D5: a link from before trips had ids names the trip, which no
  // longer finds it — it lands on the trip list with a notice instead.
  group('authRedirectTarget — old ?project= trip links (issue #681)', () {
    for (final route in [
      '/app',
      '/view',
      '/stats',
      '/project-settings',
      '/strava-import',
      '/polarsteps-import',
      '/photo-upgrade',
    ]) {
      test('$route?project=<name> goes to the list with the out-of-date notice',
          () async {
        final target = await authRedirectTarget(_loggedInAuth('user-1'),
            Uri.parse('$route?project=Trip%20A&owner=7'));
        expect(target, '/projects?notice=stale-link');
        expect(ProjectsNotice.parse(Uri.parse(target!).queryParameters['notice']),
            ProjectsNotice.staleLink);
      });
    }

    test('a ?trip= link is left alone, even with a stray project param',
        () async {
      final auth = _loggedInAuth('user-1');
      expect(await authRedirectTarget(auth, Uri.parse('/view?trip=abc')),
          isNull);
      expect(
          await authRedirectTarget(
              auth, Uri.parse('/view?trip=abc&project=Trip')),
          isNull);
    });

    test('a project param on a route that opens no trip is left alone',
        () async {
      expect(
          await authRedirectTarget(
              _loggedInAuth('user-1'), Uri.parse('/settings?project=Trip')),
          isNull);
    });

    test('the notice says the link is out of date', () {
      expect(ProjectsNotice.staleLink.message,
          'This link is out of date. Open the trip from your list.');
    });

    testWidgets('the real router lands on the list and shows the notice',
        (tester) async {
      final auth = _loggedInAuth('user-1');
      late GoRouter router;
      await tester.pumpWidget(
        MultiProvider(
          providers: [
            ChangeNotifierProvider<AuthNotifier>.value(value: auth),
            ChangeNotifierProvider<OnboardingNotifier>(
                create: (_) => OnboardingNotifier(true)),
            ChangeNotifierProvider<ProjectNotifier>(
                create: (_) => _TestProjectNotifier(_FakeProjectService())),
            ChangeNotifierProvider<ThemeNotifier>(
                create: (_) => ThemeNotifier()),
            ChangeNotifierProvider<ProjectsNotifier>(
                create: (_) => ProjectsNotifier(ProjectsService())),
          ],
          child: Builder(
            builder: (context) {
              router = buildRouter(context);
              return MaterialApp.router(routerConfig: router);
            },
          ),
        ),
      );
      await tester.pump();
      await tester.pump();

      router.go('/view?project=${Uri.encodeComponent('Trip A')}');
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));
      await tester.pump(const Duration(milliseconds: 50));

      expect(router.routeInformationProvider.value.uri.path, '/projects');
      expect(find.byType(ProjectsScreen), findsOneWidget);
      expect(find.text(ProjectsNotice.staleLink.message), findsOneWidget);
    });
  });
}
