// Issue #679: a trip renamed in Project settings left the trip screen on the
// old name — its URL, every request it built from it (video plan, exports,
// poster, imports), the manage → view toggle and the last-opened project all
// 404ed until the trip was reopened. The screen now follows the rename the
// notifier records whenever it is on top again, however settings was left
// and whenever the rename answered (docs/plans/TRIP_RENAME_FOLLOW_PLAN.md).

import 'dart:async';
import 'dart:convert';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/core/last_opened_project.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/app_screen.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

// As in app_screen_remount_load_guard_test.dart: no real load requests.
class _FakeProjectService extends ProjectService {
  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async => {
        'name': ref.name,
        'activities': <dynamic>[],
        'items': <dynamic>[],
        'people': <dynamic>[],
        'groups': <dynamic>[],
      };

  @override
  Future<Map<String, dynamic>> getLowResGeo(ProjectRef ref) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> getGeo(ProjectRef ref,
          {bool bypassCache = false}) async =>
      {'type': 'FeatureCollection', 'features': <dynamic>[]};

  @override
  Future<Map<String, dynamic>> getDetails(ProjectRef ref,
          {bool bypassCache = false}) async =>
      getDetailsMeta(ref);
}

class _CountingProjectNotifier extends ProjectNotifier {
  _CountingProjectNotifier(super.service);

  int loadCallCount = 0;

  @override
  bool get loadOwnerExtras => false;

  @override
  Future<void> load(ProjectRef ref) {
    loadCallCount++;
    return super.load(ref);
  }
}

/// Holds the rename's answer back until completed, when set.
Completer<void>? putGate;

/// The rename PUTs the server saw, by path.
late List<String> puts;

ApiClient _api() => ApiClient(
      httpClient: MockClient((req) async {
        if (req.method == 'PUT' && req.url.path == '/api/projects/Trip') {
          puts.add(req.url.path);
          await putGate?.future;
          final body = jsonDecode(req.body) as Map<String, dynamic>;
          return http.Response(
              jsonEncode({'name': body['new_name'], 'trip_start': null}), 200);
        }
        return http.Response('{}', 200);
      }),
    );

/// Stands in for Project settings: rename and close, start a rename without
/// waiting for it, or close.
class _SettingsStub extends StatelessWidget {
  const _SettingsStub();

  @override
  Widget build(BuildContext context) {
    final n = context.read<ProjectNotifier>();
    return Scaffold(
      body: Column(children: [
        TextButton(
          onPressed: () async {
            await n.renameProject('Alps');
            if (context.mounted) context.pop();
          },
          child: const Text('Rename and close'),
        ),
        TextButton(
          onPressed: () => n.renameProject('Alps'),
          child: const Text('Rename'),
        ),
        TextButton(
          onPressed: () => context.pop(),
          child: const Text('Close'),
        ),
      ]),
    );
  }
}

/// Any other page pushed from the trip screen (R2-3).
class _StatsStub extends StatelessWidget {
  const _StatsStub();

  @override
  Widget build(BuildContext context) => Scaffold(
        body: TextButton(
          onPressed: () => context.pop(),
          child: const Text('Stats back'),
        ),
      );
}

class _Harness {
  _Harness(this.router, this.notifier);
  final GoRouter router;
  final _CountingProjectNotifier notifier;

  Uri get location => router.routerDelegate.currentConfiguration.uri;
}

/// Bounded frames: AppScreen mounts a real map that never quiesces, so
/// pumpAndSettle() is not usable.
Future<void> _frames(WidgetTester tester, [int n = 10]) async {
  for (var i = 0; i < n; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
}

Future<_Harness> _pumpTrip(WidgetTester tester) async {
  final auth = AuthNotifier(AuthService());
  auth.updateUser(const {
    'id': 'user-1',
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  final notifier = _CountingProjectNotifier(_FakeProjectService());
  final router = GoRouter(
    initialLocation: '/app?project=Trip',
    routes: [
      GoRoute(
        path: '/app',
        builder: (context, state) => AppScreen(
          projectName: state.uri.queryParameters['project'] ?? '',
          ownerId: int.tryParse(state.uri.queryParameters['owner'] ?? ''),
        ),
      ),
      GoRoute(
          path: '/view',
          builder: (context, state) => const Scaffold(body: Text('view'))),
      GoRoute(
          path: '/project-settings',
          builder: (context, state) => const _SettingsStub()),
      GoRoute(path: '/stats', builder: (context, state) => const _StatsStub()),
    ],
  );
  await tester.pumpWidget(MultiProvider(
    providers: [
      ChangeNotifierProvider<AuthNotifier>.value(value: auth),
      ChangeNotifierProvider<ProjectNotifier>.value(value: notifier),
    ],
    child: MaterialApp.router(routerConfig: router),
  ));
  await tester.pump();
  for (var i = 0; i < 20 && notifier.isLoading; i++) {
    await tester.pump(const Duration(milliseconds: 50));
  }
  await _frames(tester);
  expect(notifier.loadCallCount, 1);
  expect(notifier.ref?.name, 'Trip');
  return _Harness(router, notifier);
}

Future<void> _openSettings(WidgetTester tester) async {
  await tester.tap(find.byTooltip('Project settings'));
  await _frames(tester);
  expect(find.byType(_SettingsStub), findsOneWidget);
}

void main() {
  late ApiClient savedApi;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    savedApi = api;
    api = _api();
    putGate = null;
    puts = [];
  });

  tearDown(() => api = savedApi);

  testWidgets(
      'a rename in settings moves the trip screen to the new name, keeping '
      'its State and data', (tester) async {
    final h = await _pumpTrip(tester);
    final state = tester.state(find.byType(AppScreen));

    await _openSettings(tester);
    await tester.tap(find.text('Rename and close'));
    await _frames(tester);

    expect(h.location.path, '/app');
    expect(h.location.queryParameters['project'], 'Alps');
    expect(identical(tester.state(find.byType(AppScreen)), state), isTrue,
        reason: 'the replace must keep the screen, not remount it');
    expect(h.notifier.loadCallCount, 1);
    expect(h.notifier.pendingRenameFrom, isNull);

    // What every request this screen builds reads: the reported video plan
    // goes through fetchVideoPlan(ref: widget.projectRef).
    final screen = tester.widget<AppScreen>(find.byType(AppScreen));
    expect(screen.projectRef.path('/video/plan'),
        '/api/projects/Alps/video/plan');

    expect((await readLastOpenedProject('user-1'))?.name, 'Alps');

    await tester.tap(find.byTooltip('View mode'));
    await _frames(tester);
    expect(h.location.path, '/view');
    expect(h.location.queryParameters['project'], 'Alps');
  });

  testWidgets('closing settings without a rename leaves the trip on its name',
      (tester) async {
    final h = await _pumpTrip(tester);

    await _openSettings(tester);
    await tester.tap(find.text('Close'));
    await _frames(tester);

    expect(h.location.queryParameters['project'], 'Trip');
    expect(h.notifier.loadCallCount, 1);
    expect((await readLastOpenedProject('user-1'))?.name, 'Trip');
  });

  testWidgets(
      'R1-1: settings closed before the rename answers still ends on the new '
      'name', (tester) async {
    final h = await _pumpTrip(tester);
    putGate = Completer<void>();

    await _openSettings(tester);
    await tester.tap(find.text('Rename'));
    await _frames(tester, 2);
    expect(puts, ['/api/projects/Trip']);
    await tester.tap(find.text('Close'));
    await _frames(tester);
    expect(h.location.queryParameters['project'], 'Trip');

    putGate!.complete();
    await _frames(tester);

    expect(h.location.queryParameters['project'], 'Alps');
    expect(h.notifier.loadCallCount, 1);
  });

  testWidgets(
      'R2-2: settings left by a page-list change (browser Back) still ends on '
      'the new name', (tester) async {
    final h = await _pumpTrip(tester);
    final state = tester.state(find.byType(AppScreen));

    await _openSettings(tester);
    await tester.tap(find.text('Rename'));
    await _frames(tester);
    // The rename answered while settings is on top: nothing moves yet.
    expect(h.notifier.pendingRenameFrom?.name, 'Trip');
    expect(find.byType(_SettingsStub), findsOneWidget);

    // No push future completes: the page list just changes under it.
    h.router.go('/app?project=Trip');
    await _frames(tester);

    expect(h.location.path, '/app');
    expect(h.location.queryParameters['project'], 'Alps');
    expect(identical(tester.state(find.byType(AppScreen)), state), isTrue);
    expect(h.notifier.loadCallCount, 1);
  });

  testWidgets(
      'R2-3: a page opened from the trip screen while the rename is in flight '
      'is left alone; the rename is followed once it closes', (tester) async {
    final h = await _pumpTrip(tester);
    putGate = Completer<void>();

    await _openSettings(tester);
    await tester.tap(find.text('Rename'));
    await _frames(tester, 2);
    await tester.tap(find.text('Close'));
    await _frames(tester);

    await tester.tap(find.byTooltip('Statistics'));
    await _frames(tester);
    final stats = tester.element(find.byType(_StatsStub));
    expect(GoRouterState.of(stats).uri.queryParameters['project'], 'Trip');

    putGate!.complete();
    await _frames(tester);

    // The other page stays on top, untouched: the same element, same URL.
    expect(identical(tester.element(find.byType(_StatsStub)), stats), isTrue);
    expect(GoRouterState.of(stats).uri.queryParameters['project'], 'Trip');
    expect(h.location.queryParameters['project'], 'Trip');
    expect(h.notifier.pendingRenameFrom?.name, 'Trip');

    await tester.tap(find.text('Stats back'));
    await _frames(tester);

    expect(h.location.path, '/app');
    expect(h.location.queryParameters['project'], 'Alps');
    expect(h.notifier.loadCallCount, 1);
  });
}
