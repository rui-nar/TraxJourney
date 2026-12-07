/// Changing the password in Settings keeps this device signed in — issue #693.
///
/// The change ends every session of the account, this device's included, and
/// answers with a new token. Settings stores it, so the next request carries
/// it; the old one would get a session 401 and sign the device out.
library;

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
import 'package:traxjourney_client/src/settings/settings_screen.dart';
import 'package:traxjourney_client/src/settings/settings_service.dart';
import 'package:traxjourney_client/src/settings/theme_notifier.dart';

import '../helpers/signed_in.dart';

http.Response _json(int status, Object body, {Map<String, String>? headers}) =>
    http.Response(jsonEncode(body), status,
        headers: {'content-type': 'application/json', ...?headers});

void main() {
  final oldToken = fakeJwt(sub: 7);
  // Same account, a different token: the server minted it at the new epoch.
  final newToken = '${fakeJwt(sub: 7)}2';
  late List<String?> sentTokens;
  late bool changed;
  late AuthNotifier auth;

  setUp(() {
    SharedPreferences.setMockInitialValues({});
    sentTokens = [];
    changed = false;
    signInAs(7, httpClient: MockClient((req) async {
      final bearer = req.headers['Authorization'];
      if (req.url.path == '/api/auth/change-password') {
        changed = true;
        return _json(200, {
          'access_token': newToken,
          'token_type': 'bearer',
          'user': {
            'id': '7',
            'email': 'a@example.com',
            'display_name': 'A',
            'auth_provider': 'local',
          },
        });
      }
      if (req.url.path == '/api/after') sentTokens.add(bearer);
      // The change ended the old token's session.
      if (changed && bearer == 'Bearer $oldToken') {
        return _json(401, {'detail': 'Session expired'},
            headers: {'www-authenticate': 'Bearer error="invalid_token"'});
      }
      if (req.url.path == '/api/billing/me') {
        return _json(200, {'billing_enabled': false});
      }
      return _json(200, {});
    }));
    expect(api.rawSessionToken, oldToken);
    auth = AuthNotifier(AuthService())
      ..updateUser({'id': '7', 'email': 'a@example.com'});
  });

  Future<void> pumpScreen(WidgetTester tester) async {
    tester.view.physicalSize = const Size(800, 4000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.reset);
    final router = GoRouter(routes: [
      GoRoute(
          path: '/',
          builder: (_, _) => SettingsScreen(service: _FakeSettingsService())),
    ]);
    await tester.pumpWidget(MultiProvider(
      providers: [
        ChangeNotifierProvider<AuthNotifier>.value(value: auth),
        ChangeNotifierProvider<ThemeNotifier>(create: (_) => ThemeNotifier()),
      ],
      child: MaterialApp.router(routerConfig: router),
    ));
    await tester.pumpAndSettle();
  }

  testWidgets('stores the returned token, so the next request carries it',
      (tester) async {
    await pumpScreen(tester);

    await tester.enterText(
        find.widgetWithText(TextField, 'Current password'), 'old-pw');
    await tester.enterText(
        find.widgetWithText(TextField, 'New password'), 'new-pw');
    await tester.enterText(
        find.widgetWithText(TextField, 'Confirm new password'), 'new-pw');
    final button = find.widgetWithText(OutlinedButton, 'Change password');
    await tester.ensureVisible(button);
    await tester.tap(button);
    // Narrow pumps: the spinner never settles while a request is out.
    for (var i = 0; i < 5; i++) {
      await tester.pump();
    }
    expect(find.text('Password changed'), findsOneWidget);

    await tester.runAsync(() => api.get('/api/after'));

    expect(sentTokens, ['Bearer $newToken']);
    expect(auth.user, isNotNull);
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.getKeys().map(prefs.get), contains(newToken));
  });
}

class _FakeSettingsService extends SettingsService {
  // The screen loads these on init — stub them so nothing hits the network.
  // changePassword is left real, so it goes through the swapped `api`.
  @override
  Future<bool> getStravaStatus() async => false;

  @override
  Future<Map<String, dynamic>> getPolarstepsStatus() async =>
      {'connected': false};

  @override
  Future<Map<String, dynamic>> getProfile() async => {
        'display_name': 'A',
        'email': 'a@example.com',
        'auth_provider': 'local',
      };

  @override
  Future<List<Map<String, dynamic>>> listBackups() async => [];

  @override
  Future<Map<String, dynamic>> getImmichStatus() async => {'connected': false};
}
