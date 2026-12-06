// The trip-settings colour dialog (issue #674): flex_color_picker's wheel with
// an editable #RRGGBB code. These tests drive the real ProjectSettingsScreen
// in a dark material_ui app with NO MaterialUiCompatibilityBridge, so the
// dialog must work without any SDK Material ancestor or localizations.

import 'package:material_ui/material_ui.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';

import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';
import 'package:traxjourney_client/src/projects/project_settings_screen.dart';

Future<void> _frames(WidgetTester tester, [int n = 8]) async {
  for (var i = 0; i < n; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _pumpSettings(WidgetTester tester) async {
  // Under 600 logical px the settings sidebar renders icon-only.
  tester.view.physicalSize = const Size(520, 1000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);

  final n = ProjectNotifier(ProjectService())
    ..ref = const ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
  final router = GoRouter(routes: [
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
    child: MaterialApp.router(
      theme: ThemeData(brightness: Brightness.light),
      darkTheme: ThemeData(brightness: Brightness.dark),
      themeMode: ThemeMode.dark,
      routerConfig: router,
    ),
  ));
  router.go('/settings');
  await _frames(tester);
  await tester.tap(find.byIcon(Icons.polyline)); // Track style section
  await _frames(tester);
}

/// The colour of the first colour swatch ("Primary colour") on the screen.
Color _primarySwatch(WidgetTester tester) {
  final box = tester.widget<Container>(find
      .ancestor(of: find.byIcon(Icons.colorize), matching: find.byType(Container))
      .first);
  return (box.decoration! as BoxDecoration).color!;
}

Future<void> _openDialog(WidgetTester tester) async {
  await tester.tap(find.byIcon(Icons.colorize).first);
  await _frames(tester);
}

void main() {
  late ApiClient realApi;

  setUp(() {
    realApi = api;
    api = ApiClient(
      httpClient: MockClient((req) async {
        if (req.method == 'GET' && req.url.path.endsWith('/polarsteps/trips')) {
          return http.Response('[]', 200);
        }
        return http.Response('{}', 200);
      }),
    );
  });
  tearDown(() => api = realApi);

  testWidgets('opens with an editable #RRGGBB code and no exception',
      (tester) async {
    await _pumpSettings(tester);
    await _openDialog(tester);

    expect(tester.takeException(), isNull);
    final dialog = find.byType(AlertDialog);
    expect(dialog, findsOneWidget);
    final field = find.descendant(of: dialog, matching: find.byType(TextField));
    expect(field, findsOneWidget);
    final decoration = tester.widget<TextField>(field).decoration!;
    expect(decoration.prefixText!.trim(), '#');
  });

  testWidgets('a typed code applied with Select updates the swatch',
      (tester) async {
    await _pumpSettings(tester);
    expect(_primarySwatch(tester), isNot(const Color(0xFFFF0000)));
    await _openDialog(tester);

    await tester.enterText(
        find.descendant(
            of: find.byType(AlertDialog), matching: find.byType(TextField)),
        'FF0000');
    await _frames(tester);
    await tester.tap(find.text('Select'));
    await _frames(tester);

    expect(tester.takeException(), isNull);
    expect(find.byType(AlertDialog), findsNothing);
    expect(_primarySwatch(tester), const Color(0xFFFF0000));
  });

  testWidgets('a pasted code updates the hex field and Select applies it',
      (tester) async {
    tester.binding.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, (call) async {
      if (call.method == 'Clipboard.getData') {
        return <String, dynamic>{'text': '#FF0000'};
      }
      return null;
    });
    addTearDown(() => tester.binding.defaultBinaryMessenger
        .setMockMethodCallHandler(SystemChannels.platform, null));

    await _pumpSettings(tester);
    expect(_primarySwatch(tester), isNot(const Color(0xFFFF0000)));
    await _openDialog(tester);

    await tester.sendKeyDownEvent(LogicalKeyboardKey.controlLeft);
    await tester.sendKeyDownEvent(LogicalKeyboardKey.keyV);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.keyV);
    await tester.sendKeyUpEvent(LogicalKeyboardKey.controlLeft);
    await _frames(tester);

    final field = find.descendant(
        of: find.byType(AlertDialog), matching: find.byType(TextField));
    expect(tester.widget<TextField>(field).controller!.text.toUpperCase(),
        contains('FF0000'));

    await tester.tap(find.text('Select'));
    await _frames(tester);

    expect(tester.takeException(), isNull);
    expect(_primarySwatch(tester), const Color(0xFFFF0000));
  });

  testWidgets('a typed code followed by Cancel leaves the colour unchanged',
      (tester) async {
    await _pumpSettings(tester);
    final before = _primarySwatch(tester);
    await _openDialog(tester);

    await tester.enterText(
        find.descendant(
            of: find.byType(AlertDialog), matching: find.byType(TextField)),
        'FF0000');
    await _frames(tester);
    await tester.tap(find.text('Cancel'));
    await _frames(tester);

    expect(tester.takeException(), isNull);
    expect(find.byType(AlertDialog), findsNothing);
    expect(_primarySwatch(tester), before);
  });
}
