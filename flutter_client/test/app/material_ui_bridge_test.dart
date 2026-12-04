// Widgets from packages that still import the SDK's material.dart (fl_chart,
// flutter_colorpicker, flutter_map, file_picker's web UI) look the theme up
// through that library's Theme.of, which cannot see the app's material_ui
// theme. Without MaterialUiCompatibilityBridge in the app's builder they fall
// back to Material's default colours and fonts, and nothing fails (#665).
//
// So the probe below reads the theme the way such a package does, from a
// route inside the app's real MaterialApp.router configuration.

import 'dart:convert';

// The SDK's material library, deprecated since Flutter 3.47. Imported here on
// purpose: it is what a third-party package still sees, and this test checks
// that it sees the app's theme. Every other file imports material_ui. The
// ignore is the material_ui guide's recommended form (the bridge is deprecated
// by design); it goes with the bridge in the bridge-removal follow-up to #665.
// ignore: deprecated_member_use
import 'package:flutter/material.dart' as legacy;
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:material_ui/material_ui.dart';
import 'package:provider/provider.dart';
import 'package:traxjourney_client/main.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/core/app_version.dart';
import 'package:traxjourney_client/src/core/design_tokens.dart';
import 'package:traxjourney_client/src/core/theme.dart';

/// Records what a material.dart widget sees from where it is mounted.
class _LegacyProbe extends StatelessWidget {
  const _LegacyProbe(this.onBuild);

  final void Function(legacy.ThemeData theme,
      legacy.MaterialLocalizations? localizations) onBuild;

  @override
  Widget build(BuildContext context) {
    onBuild(
      legacy.Theme.of(context),
      Localizations.of<legacy.MaterialLocalizations>(
          context, legacy.MaterialLocalizations),
    );
    return const SizedBox.shrink();
  }
}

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

Future<(legacy.ThemeData, legacy.MaterialLocalizations?)> _pumpProbe(
    WidgetTester tester, ThemeMode mode) async {
  legacy.ThemeData? theme;
  legacy.MaterialLocalizations? localizations;
  final router = GoRouter(routes: [
    GoRoute(
      path: '/',
      builder: (_, _) => _LegacyProbe((t, l) {
        theme = t;
        localizations = l;
      }),
    ),
  ]);
  addTearDown(router.dispose);

  await tester.pumpWidget(
    ChangeNotifierProvider<AuthNotifier>(
      create: (_) => AuthNotifier(AuthService()),
      child: buildAppShell(routerConfig: router, themeMode: mode),
    ),
  );
  await tester.pump();
  expect(theme, isNotNull, reason: 'the probe route was not built');
  return (theme!, localizations);
}

void main() {
  setUp(_stubApi);

  for (final (mode, appTheme) in [
    (ThemeMode.light, lightTheme),
    (ThemeMode.dark, darkTheme),
  ]) {
    testWidgets('material.dart widgets see the app theme in ${mode.name} mode',
        (tester) async {
      final (seen, localizations) = await _pumpProbe(tester, mode);

      expect(seen.brightness, appTheme.brightness);
      expect(seen.colorScheme.primary, appTheme.colorScheme.primary);
      expect(seen.colorScheme.surface, appTheme.colorScheme.surface);
      expect(seen.textTheme.bodyMedium?.fontFamily, kFontFamily);
      expect(seen.textTheme.titleLarge?.fontFamily, kFontFamily);
      // A material.dart TextField or tooltip throws without these.
      expect(localizations, isNotNull);
    });
  }

  test('light and dark primaries differ, so the dark case is not vacuous', () {
    expect(darkTheme.colorScheme.primary,
        isNot(lightTheme.colorScheme.primary));
  });
}
