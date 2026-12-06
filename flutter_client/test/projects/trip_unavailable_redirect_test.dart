// #681 D11: a trip whose load answers 404 was deleted or its access removed —
// renames no longer cause 404s, since trips are addressed by id. Own or
// shared, the screen goes to the trip list with "This trip is no longer
// available." and forgets the trip as last-opened, so the bare-root redirect
// cannot loop back into it. (It replaces #111's shared-only recovery and the
// own-trip dead-end error state.)

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/core/last_opened_project.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/app_screen.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/projects_screen.dart';
import 'package:traxjourney_client/src/projects/view_screen.dart';

/// Every trip request 404s, as for a deleted trip or a removed membership.
class _GoneProjectService extends ProjectService {
  _GoneProjectService([this.metaStatus = 404]);

  /// What /meta answers; geo requests are always 404.
  final int metaStatus;

  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async =>
      throw ApiException(metaStatus, '{"detail":"Project not found"}');

  @override
  Future<Map<String, dynamic>> getLowResGeo(ProjectRef ref) async =>
      throw ApiException(404, '{"detail":"Project not found"}');

  @override
  Future<Map<String, dynamic>> getGeo(ProjectRef ref,
          {bool bypassCache = false}) async =>
      throw ApiException(404, '{"detail":"Project not found"}');

  @override
  Future<Map<String, dynamic>> getDetails(ProjectRef ref,
          {bool bypassCache = false}) async =>
      getDetailsMeta(ref);
}

class _TestProjectNotifier extends ProjectNotifier {
  _TestProjectNotifier(super.service);

  @override
  bool get loadOwnerExtras => false;
}

AuthNotifier _loggedInAuth() {
  final auth = AuthNotifier(AuthService());
  auth.updateUser(const {
    'id': 'user-1',
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  return auth;
}

GoRouter _router(String initial) => GoRouter(
      initialLocation: initial,
      routes: [
        GoRoute(
          path: '/app',
          builder: (_, state) =>
              AppScreen(tripId: state.uri.queryParameters['trip'] ?? ''),
        ),
        GoRoute(
          path: '/view',
          builder: (_, state) =>
              ViewScreen(tripId: state.uri.queryParameters['trip'] ?? ''),
        ),
        GoRoute(
          path: '/projects',
          builder: (_, state) => Scaffold(
            body: Text('projects ${state.uri.queryParameters['notice']}'),
          ),
        ),
      ],
    );

/// Bounded frames: the trip screens mount a real map that never quiesces.
Future<void> _frames(WidgetTester tester, [int n = 20]) async {
  for (var i = 0; i < n; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

void main() {
  setUp(() {
    SharedPreferences.setMockInitialValues({});
    projectDataCache.resetForTest();
  });

  // The notifier held the trip with its owner and role known (opened from
  // the list, then the trip went away): the reload is made with that ref,
  // and the 404 leaves whatever the role.
  for (final (label, known) in [
    ('an own trip', const ProjectRef(id: 'abc', name: 'Alps', role: 'owner')),
    (
      'a shared trip',
      const ProjectRef(id: 'abc', name: 'Alps', ownerId: 7, role: 'editor')
    ),
  ]) {
    testWidgets('AppScreen: a 404 on $label goes to the list, last-opened '
        'cleared', (tester) async {
      await saveLastOpenedProject('user-1', known);
      final notifier = _TestProjectNotifier(_GoneProjectService())
        ..loadRetryBackoff = const []
        ..ref = known
        // Not a good copy, so AppScreen loads it again.
        ..error = 'stale';
      final router = _router('/app?trip=abc');

      await tester.pumpWidget(MultiProvider(
        providers: [
          ChangeNotifierProvider<AuthNotifier>.value(value: _loggedInAuth()),
          ChangeNotifierProvider<ProjectNotifier>.value(value: notifier),
        ],
        child: MaterialApp.router(routerConfig: router),
      ));
      await _frames(tester);

      expect(notifier.loadErrorStatus, 404);
      expect(router.routeInformationProvider.value.uri.toString(),
          ProjectsNotice.tripUnavailable.location);
      expect(find.text('projects trip-unavailable'), findsOneWidget);
      expect(await readLastOpenedProject('user-1'), isNull);
      await tester.pump(const Duration(seconds: 20));
    });
  }

  // Opened from a URL: owner and role are unknown, and it leaves all the same.
  testWidgets('ViewScreen: a 404 on a trip opened by URL goes to the list, '
      'last-opened cleared', (tester) async {
    await saveLastOpenedProject(
        'user-1', const ProjectRef(id: 'abc', name: 'Alps', role: 'owner'));
    final previous = api;
    addTearDown(() => api = previous);
    api = ApiClient(
      httpClient: MockClient((req) async => http.Response(
          jsonEncode({'detail': 'Project not found'}), 404)),
    );
    final router = _router('/view?trip=abc');

    await tester.pumpWidget(MultiProvider(
      providers: [
        ChangeNotifierProvider<AuthNotifier>.value(value: _loggedInAuth()),
      ],
      child: MaterialApp.router(routerConfig: router),
    ));
    await _frames(tester);
    await tester.pump(const Duration(seconds: 20));
    await _frames(tester);

    expect(router.routeInformationProvider.value.uri.toString(),
        ProjectsNotice.tripUnavailable.location);
    expect(await readLastOpenedProject('user-1'), isNull);
  });

  // I1-1: a /meta cached on the device must not turn the 404 into an offline
  // open. Only other failures are served from the cache.
  testWidgets('AppScreen: a 404 with a cached /meta still goes to the list, '
      'last-opened cleared', (tester) async {
    const known = ProjectRef(id: 'abc', name: 'Alps', role: 'owner');
    projectDataCache.onMetaFetched(known, {'lock_version': 1, 'name': 'Alps'});
    await saveLastOpenedProject('user-1', known);
    final notifier = _TestProjectNotifier(_GoneProjectService())
      ..loadRetryBackoff = const []
      ..ref = known
      ..error = 'stale';
    final router = _router('/app?trip=abc');

    await tester.pumpWidget(MultiProvider(
      providers: [
        ChangeNotifierProvider<AuthNotifier>.value(value: _loggedInAuth()),
        ChangeNotifierProvider<ProjectNotifier>.value(value: notifier),
      ],
      child: MaterialApp.router(routerConfig: router),
    ));
    await _frames(tester);

    expect(notifier.offlineFromCache, isFalse);
    expect(notifier.loadErrorStatus, 404);
    expect(router.routeInformationProvider.value.uri.toString(),
        ProjectsNotice.tripUnavailable.location);
    expect(find.text('projects trip-unavailable'), findsOneWidget);
    expect(await readLastOpenedProject('user-1'), isNull);
    await tester.pump(const Duration(seconds: 20));
  });

  test('a 500 with a cached /meta still opens from the cache', () async {
    const known = ProjectRef(id: 'abc', name: 'Alps', role: 'owner');
    projectDataCache.onMetaFetched(known, {'lock_version': 1, 'name': 'Alps'});
    final notifier = _TestProjectNotifier(_GoneProjectService(500))
      ..loadRetryBackoff = const [];

    await notifier.load(known);

    expect(notifier.offlineFromCache, isTrue);
    expect(notifier.error, isNull);
    expect(notifier.loadErrorStatus, isNull);
  });

  test('the notice says the trip is no longer available', () {
    expect(ProjectsNotice.tripUnavailable.message,
        'This trip is no longer available.');
  });
}
