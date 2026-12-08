// Issue #716: a trip-date edit the plan refuses (the trip would grow past the
// days the plan covers) used to leave the new dates on screen as if saved,
// with nothing offering the upgrade. The dates the server holds now come
// back, the screen stays on them, saves nothing else, and opens the upgrade
// sheet once — also when the settings screen is the only route.

import 'dart:convert';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/plan_picker.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/project_settings_screen.dart';

final _refusal = jsonEncode({
  'detail': 'This would make the trip longer than your plan allows.',
  'code': 'quota_exceeded',
  'resource': 'trip_days',
  'plan': 'free',
  'limit': 14,
  'used': 14,
  'needed': 16,
});

/// Every write other than the trip-date PUT.
late List<String> otherWrites;

/// What the trip-date PUT answers.
late int datesStatus;
late String datesBody;

ApiClient _api() => ApiClient(
      httpClient: MockClient((req) async {
        if (req.method == 'PUT' && req.url.path.endsWith('/projects/Trip')) {
          final body = jsonDecode(req.body) as Map<String, dynamic>;
          if (body.containsKey('trip_end')) {
            return http.Response(datesBody, datesStatus);
          }
        }
        if (req.method == 'GET' && req.url.path.endsWith('/content-days')) {
          return http.Response(jsonEncode({'days': <String>[]}), 200);
        }
        if (req.method == 'GET' && req.url.path.endsWith('/polarsteps/trips')) {
          return http.Response('[]', 200);
        }
        if (req.url.path.startsWith('/api/billing/')) {
          return http.Response('{}', 404);
        }
        if (req.method != 'GET') otherWrites.add('${req.method} ${req.url.path}');
        return http.Response('{}', 200);
      }),
    );

Future<void> _frames(WidgetTester tester, [int n = 8]) async {
  for (var i = 0; i < n; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

/// The settings screen, above a home route or — [alone] — as the only route,
/// as when it is opened by a deep link.
Future<void> _pumpSettings(WidgetTester tester, ProjectNotifier n,
    {bool alone = false}) async {
  // Narrow, as in project_settings_trip_end_test.dart: the wide sidebar
  // overflows under the test font.
  tester.view.physicalSize = const Size(520, 1000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);

  final router = alone
      ? GoRouter(routes: [
          GoRoute(
            path: '/',
            builder: (_, _) => const ProjectSettingsScreen(tripId: 'Trip'),
          ),
        ])
      : GoRouter(routes: [
          GoRoute(
            path: '/',
            builder: (_, _) => const Scaffold(body: Text('home')),
            routes: [
              GoRoute(
                path: 'settings',
                builder: (_, _) => const ProjectSettingsScreen(tripId: 'Trip'),
              ),
            ],
          ),
        ]);
  await tester.pumpWidget(ChangeNotifierProvider<ProjectNotifier>.value(
    value: n,
    child: MaterialApp.router(routerConfig: router),
  ));
  if (!alone) router.go('/settings');
  await _frames(tester);
}

/// Moves the trip-end chip labelled [from] to [day] of the month it opens on,
/// then saves.
Future<void> _moveEndAndSave(
    WidgetTester tester, String from, String day) async {
  await tester.tap(find.text(from));
  await _frames(tester);
  await tester.tap(find.descendant(
    of: find.byType(DatePickerDialog),
    matching: find.text(day),
  ));
  await _frames(tester);
  await tester.tap(find.text('OK'));
  await _frames(tester);
  expect(find.text('Jun $day, 2026'), findsOneWidget);
  await tester.tap(find.byTooltip('Save'));
  await _frames(tester);
}

void main() {
  late ApiClient realApi;

  setUp(() {
    otherWrites = [];
    datesStatus = 402;
    datesBody = _refusal;
    realApi = api;
    api = _api();
  });
  tearDown(() => api = realApi);

  ProjectNotifier notifier() => ProjectNotifier(ProjectService())
    ..ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner')
    ..itemsFacetWriter.setTripStart('2026-06-01')
    ..itemsFacetWriter.setTripEnd('2026-06-14');

  for (final alone in [false, true]) {
    testWidgets(
        'a refused date edit shows the old dates and one sheet'
        '${alone ? ', as the only route' : ''}', (tester) async {
      final n = notifier();
      await _pumpSettings(tester, n, alone: alone);

      await _moveEndAndSave(tester, 'Jun 14, 2026', '16');

      expect(find.byType(PlanPicker), findsOneWidget);
      expect(n.itemsFacet.tripEnd, '2026-06-14');
      expect(n.error, isNull);
      expect(otherWrites, isEmpty);

      Navigator.of(tester.element(find.byType(PlanPicker))).pop();
      await _frames(tester);

      expect(find.byType(PlanPicker), findsNothing);
      expect(find.byType(ProjectSettingsScreen), findsOneWidget);
      expect(find.text('Jun 14, 2026'), findsOneWidget);
      expect(find.text('Jun 16, 2026'), findsNothing);
      expect(find.textContaining('longer than your plan'), findsNothing);
      expect(otherWrites, isEmpty);
    });
  }

  testWidgets('any other failure says so, shows the old dates, and no sheet',
      (tester) async {
    datesStatus = 500;
    datesBody = '{"detail":"Server exploded"}';
    final n = notifier();
    await _pumpSettings(tester, n);

    await _moveEndAndSave(tester, 'Jun 14, 2026', '16');

    expect(find.byType(PlanPicker), findsNothing);
    expect(find.text('Server exploded'), findsOneWidget);
    expect(find.byType(ProjectSettingsScreen), findsOneWidget);
    expect(find.text('Jun 14, 2026'), findsOneWidget);
    expect(n.itemsFacet.tripEnd, '2026-06-14');
    expect(otherWrites, isEmpty);
  });

  testWidgets('an accepted date edit saves the rest and closes',
      (tester) async {
    datesStatus = 200;
    datesBody = '{}';
    final n = notifier();
    await _pumpSettings(tester, n);

    await _moveEndAndSave(tester, 'Jun 14, 2026', '16');

    expect(find.text('home'), findsOneWidget);
    expect(n.itemsFacet.tripEnd, '2026-06-16');
    expect(otherWrites, isNotEmpty);
  });
}
