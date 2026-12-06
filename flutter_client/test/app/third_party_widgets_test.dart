// Every third-party widget the app renders, mounted inside the app's real
// MaterialApp.router configuration (buildAppShell) in light and dark mode.
//
// The app no longer wraps its pages in MaterialUiCompatibilityBridge (#674), so
// a dependency that renders SDK material.dart widgets would throw here
// (missing localizations or Material ancestor) or silently fall back to
// Material's default colours. This catches the loud case; the quiet one is
// covered by legacy_material_imports_test.dart.

import 'dart:convert';

import 'package:fl_chart/fl_chart.dart';
import 'package:flex_color_picker/flex_color_picker.dart';
import 'package:flutter_map/flutter_map.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:sign_in_with_apple/sign_in_with_apple.dart';
import 'package:traxjourney_client/main.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/core/app_version.dart';

/// VersionGate, in the app's builder, asks the server for its version.
void _stubApi() {
  final original = api;
  api = ApiClient(
    baseUrl: 'http://trax.example.com',
    httpClient: MockClient(
        (req) async => http.Response(jsonEncode({'version': 'dev'}), 200)),
  );
  addTearDown(() {
    api = original;
    serverVersion.value = null;
  });
}

Future<void> _pump(WidgetTester tester, ThemeMode mode, Widget body) async {
  tester.view.physicalSize = const Size(800, 1000);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);

  final router = GoRouter(routes: [
    GoRoute(path: '/', builder: (_, _) => Scaffold(body: body)),
  ]);
  addTearDown(router.dispose);

  await tester.pumpWidget(
    ChangeNotifierProvider<AuthNotifier>(
      create: (_) => AuthNotifier(AuthService()),
      child: buildAppShell(routerConfig: router, themeMode: mode),
    ),
  );
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 100));
}

void main() {
  setUp(_stubApi);

  final widgets = <String, Widget Function()>{
    'LineChart': () => SizedBox(
          height: 200,
          child: LineChart(LineChartData(lineBarsData: [
            LineChartBarData(spots: const [FlSpot(0, 1), FlSpot(1, 3)]),
          ])),
        ),
    'PieChart': () => SizedBox(
          height: 200,
          child: PieChart(PieChartData(sections: [
            PieChartSectionData(value: 1, title: 'a'),
            PieChartSectionData(value: 2, title: 'b'),
          ])),
        ),
    'FlutterMap': () => SizedBox(
          height: 300,
          child: FlutterMap(
            options: const MapOptions(),
            children: const [],
          ),
        ),
    'SignInWithAppleButton (enabled)': () =>
        SignInWithAppleButton(onPressed: () {}),
    'SignInWithAppleButton (disabled)': () =>
        const SignInWithAppleButton(onPressed: null),
    // The content of the trip-settings colour dialog (_pickColor), configured
    // as there.
    'colour dialog': () => AlertDialog(
          title: const Text('Pick colour'),
          content: SingleChildScrollView(
            child: ColorPicker(
              color: const Color(0xFF2196F3),
              onColorChanged: (_) {},
              pickersEnabled: const {
                ColorPickerType.wheel: true,
                ColorPickerType.primary: false,
                ColorPickerType.accent: false,
              },
              enableShadesSelection: false,
              enableOpacity: false,
              showColorCode: true,
              colorCodeReadOnly: false,
              colorCodeHasColor: true,
              copyPasteBehavior: const ColorPickerCopyPasteBehavior(
                copyFormat: ColorPickerCopyFormat.numHexRRGGBB,
              ),
            ),
          ),
        ),
  };

  for (final mode in [ThemeMode.light, ThemeMode.dark]) {
    for (final entry in widgets.entries) {
      testWidgets('${entry.key} renders in ${mode.name} mode without the bridge',
          (tester) async {
        await _pump(tester, mode, entry.value());
        expect(tester.takeException(), isNull);
      });
    }
  }
}
