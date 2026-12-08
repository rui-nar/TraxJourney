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
import 'package:traxjourney_client/src/projects/projects_notifier.dart';
import 'package:traxjourney_client/src/projects/projects_screen.dart';
import 'package:traxjourney_client/src/projects/projects_service.dart';

class _EmptyProjects extends ProjectsService {
  @override
  Future<List<Map<String, dynamic>>> list() async => [];
}

Future<void> _pump(WidgetTester tester, Map<String, dynamic> me) async {
  api = ApiClient(
      baseUrl: '',
      httpClient: MockClient((req) async => http.Response(jsonEncode(me), 200,
          headers: {'content-type': 'application/json'})));
  addTearDown(() => api = ApiClient());
  final auth = AuthNotifier(AuthService());
  auth.updateUser({
    'id': 'user-1',
    'email': 'a@x.com',
    'display_name': 'A',
    'auth_provider': 'local',
  });
  final router = GoRouter(routes: [
    GoRoute(path: '/', builder: (_, _) => const ProjectsScreen()),
    GoRoute(path: '/settings/plan', builder: (_, _) => const Text('plan page')),
  ]);
  await tester.pumpWidget(MultiProvider(
    providers: [
      ChangeNotifierProvider<AuthNotifier>.value(value: auth),
      ChangeNotifierProvider<ProjectsNotifier>.value(
          value: ProjectsNotifier(_EmptyProjects())),
    ],
    child: MaterialApp.router(routerConfig: router),
  ));
  await tester.pumpAndSettle();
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

  testWidgets('shows nothing on a self-hosted server', (tester) async {
    await _pump(tester, {'billing_enabled': false});
    expect(find.textContaining('included until'), findsNothing);
    expect(find.textContaining('Adding is paused'), findsNothing);
  });
}
