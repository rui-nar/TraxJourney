// The trips screen carries the trial / pause notice at its top (#718).

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/projects_notifier.dart';
import 'package:traxjourney_client/src/projects/projects_screen.dart';
import 'package:traxjourney_client/src/projects/projects_service.dart';
import 'package:traxjourney_client/src/projects/upload/trip_file.dart';

import 'trip_file_fixture.dart';

class _EmptyProjects extends ProjectsService {
  @override
  Future<List<Map<String, dynamic>>> list() async => [];
}

/// One own trip, which [delete] removes.
class _OneTrip extends ProjectsService {
  @override
  Future<List<Map<String, dynamic>>> list() async => [
        {'trip_id': 't1', 'name': 'Trip', 'role': 'owner'},
      ];

  @override
  Future<void> delete(String tripId) async {}
}

/// An import that succeeds and leaves the trip list as it was (a replace).
class _ReplacingNotifier extends ProjectsNotifier {
  _ReplacingNotifier() : super(_OneTrip());

  @override
  Future<({TripFile file, String defaultName, String extension})?>
      pickProjectFile() async => (
            file: MemoryTripFile([1]),
            defaultName: 'Trip',
            extension: 'traxj'
          );

  @override
  Future<String?> uploadProjectFile({
    required TripFile file,
    required String name,
    String? extension,
    ImportConflictChoice? onConflict,
  }) async =>
      't1';
}

/// How many times the screen asked `/me`; [me] is what it answers next.
int _meCalls = 0;
Map<String, dynamic> _me = {};

Future<ProjectsNotifier> _pump(WidgetTester tester, Map<String, dynamic> me,
    {ProjectsService? projects, ProjectsNotifier? using}) async {
  _meCalls = 0;
  _me = me;
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async {
        if (req.url.path == '/api/billing/me') _meCalls++;
        return http.Response(jsonEncode(_me), 200,
            headers: {'content-type': 'application/json'});
      }));
  addTearDown(() => api = ApiClient());
  final notifier = using ?? ProjectsNotifier(projects ?? _EmptyProjects());
  await notifier.load();
  final auth = AuthNotifier(AuthService());
  auth.updateUser({
    'id': 'user-1',
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  final router = GoRouter(routes: [
    GoRoute(
        path: '/',
        builder: (_, _) => const ProjectsScreen(),
        // Under '/', so the screen stays mounted after an import's go('/view').
        routes: [
          GoRoute(path: 'view', builder: (_, _) => const Text('imported')),
        ]),
    GoRoute(
        path: '/settings',
        builder: (ctx, _) => TextButton(
            onPressed: () => ctx.pop(), child: const Text('settings page'))),
    GoRoute(
        path: '/settings/plan',
        builder: (ctx, _) => TextButton(
            onPressed: () => ctx.pop(), child: const Text('plan page'))),
  ]);
  await tester.pumpWidget(MultiProvider(
    providers: [
      ChangeNotifierProvider<AuthNotifier>.value(value: auth),
      ChangeNotifierProvider<ProjectsNotifier>.value(value: notifier),
    ],
    child: MaterialApp.router(routerConfig: router),
  ));
  await tester.pumpAndSettle();
  return notifier;
}

void main() {
  final endsAt = DateTime.utc(2030, 12, 21, 12).millisecondsSinceEpoch / 1000;

  testWidgets('shows the running trial, and See plans opens the plan page',
      (tester) async {
    await _pump(tester, {
      'billing_enabled': true,
      'plan': 'tier_2',
      'status': 'none',
      'trial': {'plan': 'tier_2', 'plan_name': 'Tier 2', 'ends_at': endsAt},
      'trial_grants_plan': true,
    });
    expect(find.textContaining('Tier 2 is included until 21 December'),
        findsOneWidget);
    await tester.tap(find.text('See plans'));
    await tester.pumpAndSettle();
    expect(find.text('plan page'), findsOneWidget);
  });

  testWidgets('says adding is paused when the account is over its plan',
      (tester) async {
    await _pump(tester, {
      'billing_enabled': true,
      'plan': 'free',
      'status': 'none',
      'over_plan': true,
      'over_plan_reasons': ['projects'],
    });
    expect(find.textContaining('Adding is paused'), findsOneWidget);
    expect(find.text('• more trips than the plan includes'), findsOneWidget);
  });

  final over = {
    'billing_enabled': true,
    'plan': 'free',
    'status': 'none',
    'over_plan': true,
    'over_plan_reasons': ['projects'],
  };
  final inside = {'billing_enabled': true, 'plan': 'free', 'status': 'none'};

  testWidgets('the notice goes once a delete brings the account inside',
      (tester) async {
    final notifier = await _pump(tester, over, projects: _OneTrip());
    expect(_meCalls, 1, reason: 'one read at start, however the list arrives');
    expect(find.textContaining('Adding is paused'), findsOneWidget);

    _me = inside;
    await notifier.delete(const ProjectRef(id: 't1', name: 'Trip'));
    await tester.pumpAndSettle();
    expect(_meCalls, 2);
    expect(find.textContaining('Adding is paused'), findsNothing);
  });

  testWidgets('a delete that fails does not read again', (tester) async {
    final notifier = await _pump(tester, over, projects: _OneTrip());
    await notifier.delete(const ProjectRef(id: 'nope', name: 'x'));
    await tester.pumpAndSettle();
    expect(_meCalls, 1);
  });

  testWidgets('See plans, then back: the status is read again',
      (tester) async {
    await _pump(tester, over);
    expect(find.textContaining('Adding is paused'), findsOneWidget);
    await tester.tap(find.text('See plans'));
    await tester.pumpAndSettle();
    expect(_meCalls, 1);

    _me = inside; // bought a plan while away
    await tester.tap(find.text('plan page'));
    await tester.pumpAndSettle();
    expect(_meCalls, 2);
    expect(find.textContaining('Adding is paused'), findsNothing);
  });

  testWidgets('Settings, then back: the status is read again (I2-1)',
      (tester) async {
    await _pump(tester, over);
    expect(find.textContaining('Adding is paused'), findsOneWidget);
    await tester.tap(find.byTooltip('Settings'));
    await tester.pumpAndSettle();
    expect(_meCalls, 1);

    _me = inside; // changed plan over there
    await tester.tap(find.text('settings page'));
    await tester.pumpAndSettle();
    expect(_meCalls, 2);
    expect(find.textContaining('Adding is paused'), findsNothing);
  });

  testWidgets('a replace import that keeps the trip count reads again (I2-1)',
      (tester) async {
    await _pump(tester, over, using: _ReplacingNotifier());
    expect(_meCalls, 1);
    _me = inside;

    final button = find.textContaining('Choose .');
    await tester.ensureVisible(button);
    await tester.tap(button);
    await tester.pumpAndSettle();
    await tester.tap(find.widgetWithText(ElevatedButton, 'Import'));
    await tester.pumpAndSettle();

    expect(find.text('imported'), findsOneWidget);
    expect(_meCalls, 2);
  });

  testWidgets('shows nothing on a self-hosted server', (tester) async {
    await _pump(tester, {'billing_enabled': false});
    expect(find.textContaining('included until'), findsNothing);
    expect(find.textContaining('Adding is paused'), findsNothing);
  });
}
