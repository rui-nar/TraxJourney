/// Named routes + auth guard for the TraxJourney Flutter client.
library;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../admin/admin_screen.dart';
import '../auth/auth_notifier.dart';
import '../auth/forced_change_password_screen.dart';
import '../auth/forgot_password_screen.dart';
import '../auth/login_screen.dart';
import '../auth/onboarding_screen.dart';
import '../auth/register_screen.dart';
import '../auth/reset_password_screen.dart';
import '../auth/verify_email_screen.dart';
import '../auth/welcome_screen.dart';
import '../billing/billing_service.dart' show kPlanRoute;
import '../billing/plan_screen.dart';
import '../crypto/encryption.dart';
import '../crypto/replace_recovery_key_screen.dart';
import 'last_opened_project.dart';
import 'onboarding_notifier.dart';
import 'platform.dart';
import 'return_to.dart';
import 'splash_screen.dart' show kSplashBackground;
import '../projects/projects_screen.dart';
import '../projects/app_screen.dart';
import '../projects/incoming_gpx.dart';
import '../projects/join_trip_screen.dart';
import '../projects/poster_download_screen.dart';
import '../projects/video_download_screen.dart';
import '../projects/view_screen.dart';
import '../projects/strava_import_screen.dart';
import '../projects/strava_import_notifier.dart';
import '../projects/trip_picker_screen.dart';
import '../projects/polarsteps_import_screen.dart';
import '../projects/polarsteps_import_notifier.dart';
import '../photos/album_upgrade_notifier.dart';
import '../photos/album_upgrade_screen.dart';
import '../projects/project_settings_screen.dart';
import '../projects/project_stats_screen.dart';
import '../settings/settings_screen.dart';
import '../settings/strava_return_screen.dart';
import '../shared/shared_project_screen.dart';

/// The router's `initialLocation` for [base] on this platform, or null to let
/// the platform choose.
///
/// On web, derive the starting location from the actual browser URL so that
/// deep links (e.g. /share/TOKEN) are honoured even before auth resolves.
///
/// On Android/iOS, null is the answer that makes App Links work: go_router then
/// starts from the platform's default route, which is the path of the intent
/// that launched the app (`https://traxjourney.com/share/TOKEN` arrives as
/// `/share/TOKEN`). Returning '/' here — as this did — silently discarded every
/// incoming deep link. With no intent, the platform default is '/' anyway, so
/// a normal launch is unaffected.
String? initialLocationFor({required bool isWeb, required Uri base}) {
  if (!isWeb) return null;
  final path = base.path;
  return (path.isEmpty || path == '/') ? '/' : path;
}

/// The screen routes that open one trip, by its `?trip=<trip_id>` (#681 D4).
const _tripRoutes = {
  '/app',
  '/view',
  '/strava-import',
  '/polarsteps-import',
  '/photo-upgrade',
  '/stats',
  '/project-settings',
};

/// Reads the `trip` query param: the trip id the screen opens (#681 D4).
/// Empty when absent, which the screen's load answers with a 404.
String _tripParam(GoRouterState state) =>
    state.uri.queryParameters['trip'] ?? '';

/// The auth-guard decision for [uri] given the current [auth] state: the
/// location to redirect to, or null to stay. Extracted from buildRouter's
/// redirect callback so it can be unit-tested directly (like
/// rootRedirectTarget — see app_router_redirect_test.dart).
Future<String?> authRedirectTarget(
  AuthNotifier auth,
  Uri uri, {
  bool hasSeenOnboarding = true,
}) async {
  // Wait for restoreSession to complete before making routing decisions.
  if (auth.isLoading) return null;

  final isLoggedIn = auth.user != null;
  // Use the real browser URL path, not matchedLocation, so that timing
  // issues during auth init don't cause stale-route redirects.
  final loc = uri.path;

  // Shared-project links are accessible without login.
  if (loc.startsWith('/share/')) return null;

  // Email-verification links (issue #110) are accessible either way: the
  // recipient clicks from their inbox, which may be a different browser with
  // no session — and a signed-in user must not be bounced to /projects before
  // the token is consumed.
  if (loc.startsWith('/verify-email/')) return null;

  // Password-reset links (issue #693): the same. A signed-in user who opens
  // one sets the password and is signed in to the account it was sent for.
  // The forgot-password form is public too, and reachable signed in, since a
  // dead reset link offers it.
  if (loc.startsWith('/reset-password/')) return null;
  if (loc == '/forgot-password') return null;

  // Poster-ready/failed notification links (issue #14) — same reasoning as
  // /verify-email/ above: reached from an email, possibly with no session.
  if (loc.startsWith('/poster/')) return null;

  // Video-ready/failed notification links (docs/plans/TRIP_VIDEO_PLAN.md, U7) —
  // same as /poster/: the token is the credential, a session is optional.
  if (loc.startsWith('/video/')) return null;

  // Invite deep links (issue #106) require login. Send the visitor to
  // the login screen with the invite URL as return_to — the same
  // mechanism the shared-project screen's sign-in link uses (see
  // login_screen._returnTo) — so the token survives the login round-trip.
  if (!isLoggedIn && loc.startsWith('/join/')) {
    return '/login?return_to=${Uri.encodeComponent(loc)}';
  }

  // A .gpx opened from another app (issue #368) leads to the trip picker,
  // which needs a session. Same round-trip as an invite: the file itself waits
  // in `incomingGpx`, only the way back rides in return_to.
  if (!isLoggedIn && loc == kIncomingGpxRoute) {
    return '/login?return_to=${Uri.encodeComponent(loc)}';
  }

  // The Android return from Strava consent (docs/plans/STRAVA_CONNECT_BINDING_PLAN.md
  // D4) completes a connect for the signed-in account, so it needs a session.
  // Not carried as return_to: the pending verifier only matches the account
  // that started the connect, and the server's account check covers a
  // different one signing in.
  if (!isLoggedIn && loc == kStravaReturnRoute) return '/login';

  // On a native Android/iOS build, bare root never shows the marketing
  // WelcomeScreen (its "Sign in" button sits under the status bar there
  // anyway — it's built for a browser chrome, not a phone). First launch
  // gets the onboarding carousel; every launch after gets the login screen
  // directly. Web/desktop keep the marketing page, untouched below.
  if (!isLoggedIn && isNativeMobile && loc == '/') {
    return hasSeenOnboarding ? '/login' : '/onboarding';
  }

  // `/start` is the signed-in entry from the public home page and the
  // installed app's start_url (docs/plans/CRAWLABLE_HOME_PLAN.md, Decision 5):
  // where `/` takes a signed-in user, or the login screen when signed out.
  // Not a public page.
  if (loc == '/start') {
    return isLoggedIn ? rootRedirectTarget(auth.user?.id) : '/login';
  }

  // Redirect unauthenticated users away from protected routes.
  final isPublicPage =
      loc == '/' || loc == '/login' || loc == '/register' || loc == '/onboarding';
  if (!isLoggedIn && !isPublicPage) return '/';

  // Redirect authenticated users away from public pages. Bare root goes
  // straight to the user's last-opened project (issue #93) instead of
  // /projects, if one was recorded; otherwise falls through to /projects
  // as before.
  if (isLoggedIn && isPublicPage) {
    // Honour a pending return_to (share links, /join invites) so the
    // deep link survives even when this redirect wins the race against
    // LoginScreen._navigateAfterLogin (which applies the same guard).
    final ret = safeReturnTo(uri.queryParameters['return_to']);
    if (ret != null) return ret;
    if (loc == '/') return rootRedirectTarget(auth.user?.id);
    return '/projects';
  }

  // Force a password change when required (seeded admin / admin-reset users).
  if (isLoggedIn && auth.user!.passwordChangeRequired) {
    return loc == '/change-password' ? null : '/change-password';
  }
  // Don't linger on the change-password page once it's no longer required.
  if (loc == '/change-password') return '/projects';

  // The admin route is admin-only (the server also enforces this with 403).
  if (loc == '/admin' && !(auth.user?.isAdmin ?? false)) return '/projects';

  // A trip link from before trips had ids (`?project=<name>`, #681 D5): the
  // name no longer finds a trip, and the server does not resolve one, so the
  // trip list it is.
  final query = uri.queryParameters;
  if (_tripRoutes.contains(loc) &&
      query.containsKey('project') &&
      !query.containsKey('trip')) {
    return ProjectsNotice.staleLink.location;
  }

  return null;
}

GoRouter buildRouter(BuildContext context) {
  final authNotifier = context.read<AuthNotifier>();
  final onboardingNotifier = context.read<OnboardingNotifier>();

  // A .gpx another app opened in this one (issue #368) can arrive as the
  // platform's first route (`file://` on iOS) or as a pushed one. A file is
  // not a route: started here, BEFORE the GoRouter exists, so its guard is the
  // first to see a pushed location, and a launch file is swapped for '/'.
  final launchLocation =
      WidgetsBinding.instance.platformDispatcher.defaultRouteName;
  final launchedWithFile = !kIsWeb && isIncomingFileLocation(launchLocation);
  late final GoRouter router;
  if (!kIsWeb) {
    incomingGpx.start(
      onArrived: () => router.go(kIncomingGpxRoute),
      launchLocation: launchLocation,
    );
  }

  router = GoRouter(
    initialLocation: launchedWithFile
        ? '/'
        : initialLocationFor(isWeb: kIsWeb, base: Uri.base),
    overridePlatformDefaultLocation: launchedWithFile,
    // Re-evaluate redirect whenever auth state or the onboarding flag changes
    // (login / logout / init / onboarding markSeen()).
    refreshListenable: Listenable.merge([authNotifier, onboardingNotifier]),

    redirect: (BuildContext ctx, GoRouterState state) => authRedirectTarget(
      ctx.read<AuthNotifier>(),
      state.uri,
      hasSeenOnboarding: ctx.read<OnboardingNotifier>().hasSeenOnboarding,
    ),

    routes: [
      GoRoute(
        path: '/',
        // On native mobile the auth guard always redirects `/` away (see
        // authRedirectTarget above) — but that redirect is async, so a plain
        // `WelcomeScreen()` here would still get mounted and painted for a
        // frame first, flashing the marketing page in between the splash
        // disappearing and the redirect landing on /login. Painting the
        // splash's own background instead makes that frame invisible.
        builder: (context, state) => isNativeMobile
            ? const ColoredBox(color: kSplashBackground)
            : const WelcomeScreen(),
      ),
      GoRoute(
        path: '/start',
        // Always redirected away; the splash box hides the frame before that.
        builder: (context, state) => const ColoredBox(color: kSplashBackground),
      ),
      GoRoute(
        path: '/onboarding',
        builder: (context, state) => const OnboardingScreen(),
      ),
      GoRoute(
        path: '/login',
        builder: (context, state) => const LoginScreen(),
      ),
      GoRoute(
        path: '/register',
        builder: (context, state) => const RegisterScreen(),
      ),
      GoRoute(
        path: '/change-password',
        builder: (context, state) => const ForcedChangePasswordScreen(),
      ),
      GoRoute(
        path: '/admin',
        builder: (context, state) => AdminScreen(),
      ),
      GoRoute(
        path: '/projects',
        builder: (context, state) => ProjectsScreen(
            notice: ProjectsNotice.parse(state.uri.queryParameters['notice'])),
      ),
      GoRoute(
        path: '/app',
        builder: (context, state) {
          return AppScreen(
            tripId: _tripParam(state),
            initialLat: double.tryParse(state.uri.queryParameters['lat'] ?? ''),
            initialLng: double.tryParse(state.uri.queryParameters['lng'] ?? ''),
            initialZoom: double.tryParse(state.uri.queryParameters['zoom'] ?? ''),
          );
        },
      ),
      GoRoute(
        path: '/view',
        builder: (context, state) {
          return ViewScreen(
            tripId: _tripParam(state),
            initialLat: double.tryParse(state.uri.queryParameters['lat'] ?? ''),
            initialLng: double.tryParse(state.uri.queryParameters['lng'] ?? ''),
            initialZoom: double.tryParse(state.uri.queryParameters['zoom'] ?? ''),
          );
        },
      ),
      GoRoute(
        path: '/strava-import',
        builder: (context, state) {
          return ChangeNotifierProvider(
            create: (_) => StravaImportNotifier(),
            child: StravaImportScreen(tripId: _tripParam(state)),
          );
        },
      ),
      GoRoute(
        path: '/polarsteps-import',
        builder: (context, state) {
          return ChangeNotifierProvider(
            create: (_) => PolarstepsImportNotifier(),
            child: PolarstepsImportScreen(tripId: _tripParam(state)),
          );
        },
      ),
      GoRoute(
        path: '/photo-upgrade',
        builder: (context, state) {
          return ChangeNotifierProvider(
            create: (_) => AlbumUpgradeNotifier(),
            child: AlbumUpgradeScreen(tripId: _tripParam(state)),
          );
        },
      ),
      GoRoute(
        path: '/stats',
        builder: (context, state) {
          // Tags/groups come from the ambient ProjectNotifier, not
          // GoRouterState.extra — extra isn't URL-encoded, so it's lost on a
          // forced reload (issue #76 follow-up). See ProjectStatsScreen.
          return ProjectStatsScreen(tripId: _tripParam(state));
        },
      ),
      GoRoute(
        path: '/project-settings',
        builder: (context, state) {
          return ProjectSettingsScreen(tripId: _tripParam(state));
        },
      ),
      GoRoute(
        path: '/settings',
        builder: (context, state) => const SettingsScreen(),
      ),
      GoRoute(
        // Android opens traxjourney://app/strava-return?… after Strava
        // consent (docs/plans/STRAVA_CONNECT_BINDING_PLAN.md D4). The route sees
        // the URI's path; scheme and host stay on state.uri.
        path: kStravaReturnRoute,
        builder: (context, state) {
          final q = state.uri.queryParameters;
          return StravaReturnScreen(
            code: q['code'],
            state: q['state'],
            strava: q['strava'],
            reason: q['reason'],
          );
        },
      ),
      GoRoute(
        // Opened from the projects-screen banner (Decision 16).
        path: kReplaceRecoveryKeyRoute,
        builder: (context, state) =>
            ReplaceRecoveryKeyScreen(service: encryption),
      ),
      GoRoute(
        // A real route rather than a pushed MaterialPageRoute: the payment
        // provider redirects the browser here by URL after checkout or a plan
        // change (issue #153), carrying ?checkout=success|cancelled.
        path: kPlanRoute,
        builder: (context, state) => PlanScreen(
          checkoutOutcome: state.uri.queryParameters['checkout'],
        ),
      ),
      GoRoute(
        path: '/join/:token',
        builder: (context, state) =>
            JoinTripScreen(token: state.pathParameters['token']!),
      ),
      GoRoute(
        path: '/verify-email/:token',
        builder: (context, state) =>
            VerifyEmailScreen(token: state.pathParameters['token']!),
      ),
      GoRoute(
        path: '/forgot-password',
        // The login screen passes the address it holds as `extra`.
        builder: (context, state) => ForgotPasswordScreen(
            initialEmail: state.extra is String ? state.extra as String : null),
      ),
      GoRoute(
        path: '/reset-password/:token',
        builder: (context, state) =>
            ResetPasswordScreen(token: state.pathParameters['token']!),
      ),
      GoRoute(
        path: '/poster/:token',
        builder: (context, state) =>
            PosterDownloadScreen(token: state.pathParameters['token']!),
      ),
      GoRoute(
        path: '/video/:token',
        builder: (context, state) =>
            VideoDownloadScreen(token: state.pathParameters['token']!),
      ),
      GoRoute(
        path: '/share/:token',
        builder: (context, state) {
          final token = state.pathParameters['token']!;
          // Optional deep link to a specific memory by its stable public_id.
          final memoryPublicId = state.uri.queryParameters['memory'];
          return SharedProjectScreen(
            token: token,
            initialMemoryPublicId: memoryPublicId,
          );
        },
      ),
      GoRoute(
        path: kIncomingGpxRoute,
        builder: (context, state) => const TripPickerScreen(),
      ),
    ],
  );
  return router;
}
