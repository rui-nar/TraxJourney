import 'package:material_ui/material_ui.dart';
import 'package:flutter/gestures.dart' show TapGestureRecognizer;
import 'package:flutter_test/flutter_test.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:traxjourney_client/src/api/client.dart' show ApiException;
import 'package:traxjourney_client/src/auth/auth_notifier.dart';
import 'package:traxjourney_client/src/auth/auth_service.dart';
import 'package:traxjourney_client/src/shared/shared_project_screen.dart';

/// Guards issue #147: the guest and view-only banners on the shared-trip
/// screen must wrap instead of overflowing at phone width.
void main() {
  Future<void> pumpAtPhoneWidth(WidgetTester tester, Widget banner) async {
    tester.view.physicalSize = const Size(400, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: banner)));
    await tester.pump();
  }

  testWidgets('AnonBanner does not overflow at phone width', (tester) async {
    await pumpAtPhoneWidth(tester, const AnonBanner(token: 'tok123'));
    expect(tester.takeException(), isNull);
  });

  testWidgets('ViewOnlyBanner does not overflow at phone width',
      (tester) async {
    await pumpAtPhoneWidth(tester, const ViewOnlyBanner());
    expect(tester.takeException(), isNull);
  });

  testWidgets('AnonBanner does not overflow at large text scale',
      (tester) async {
    tester.view.physicalSize = const Size(400, 800);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      MaterialApp(
        home: MediaQuery(
          data: const MediaQueryData(textScaler: TextScaler.linear(2.0)),
          child: const Scaffold(body: AnonBanner(token: 'tok123')),
        ),
      ),
    );
    await tester.pump();
    expect(tester.takeException(), isNull);
  });

  group('guest prompt (#712)', () {
    setUp(() => SharedPreferences.setMockInitialValues({}));

    /// Pumps [AnonBanner] inside a router whose other routes show their path.
    Future<void> pumpRouted(WidgetTester tester, {double width = 400}) async {
      tester.view.physicalSize = Size(width, 800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final router = GoRouter(
        initialLocation: '/share/tok123',
        routes: [
          GoRoute(
            path: '/share/:token',
            builder: (_, _) =>
                const Scaffold(body: AnonBanner(token: 'tok123')),
          ),
          GoRoute(
            path: '/register',
            builder: (_, _) => const Scaffold(body: Text('REGISTER PAGE')),
          ),
          GoRoute(
            path: '/login',
            builder: (_, state) => Scaffold(
                body: Text('LOGIN PAGE ${state.uri.queryParameters['return_to']}')),
          ),
        ],
      );
      await tester.pumpWidget(MaterialApp.router(routerConfig: router));
      await tester.pump();
    }

    testWidgets('a guest sees the button, and it goes to /register',
        (tester) async {
      await pumpRouted(tester);
      expect(find.widgetWithText(FilledButton, 'Create your own trip'),
          findsOneWidget);
      await tester.tap(find.text('Create your own trip'));
      await tester.pumpAndSettle();
      expect(find.text('REGISTER PAGE'), findsOneWidget);
    });

    testWidgets('the log-in link still goes to login with return_to',
        (tester) async {
      await pumpRouted(tester);
      final rich = tester.widget<RichText>(find.byWidgetPredicate((w) =>
          w is RichText && w.text.toPlainText().contains('login/register')));
      bool tapped = false;
      rich.text.visitChildren((span) {
        if (span is TextSpan && span.text == 'login/register') {
          (span.recognizer as TapGestureRecognizer).onTap!();
          tapped = true;
        }
        return true;
      });
      expect(tapped, isTrue);
      await tester.pumpAndSettle();
      expect(find.text('LOGIN PAGE /share/tok123'), findsOneWidget);
    });

    testWidgets('no overflow at 320 logical pixels wide', (tester) async {
      await pumpRouted(tester, width: 320);
      expect(tester.takeException(), isNull);
      expect(find.text('Create your own trip'), findsOneWidget);
    });

    testWidgets('no overflow at 320 wide with large text', (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      await tester.pumpWidget(
        MaterialApp(
          home: MediaQuery(
            data: const MediaQueryData(textScaler: TextScaler.linear(2.0)),
            child: const Scaffold(body: AnonBanner(token: 'tok123')),
          ),
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
    });

    Future<void> pumpScreen(WidgetTester tester, AuthNotifier auth) async {
      final previousReporter = reportTestException;
      reportTestException = (details, description) {
        if (details.exception is! ApiException) {
          previousReporter(details, description);
        }
      };
      addTearDown(() => reportTestException = previousReporter);
      await tester.pumpWidget(MaterialApp(
        home: ChangeNotifierProvider<AuthNotifier>.value(
          value: auth,
          child: const SharedProjectScreen(token: 'tok'),
        ),
      ));
      for (var i = 0; i < 10 && find.byType(ViewOnlyBanner).evaluate().isEmpty;
          i++) {
        await tester.runAsync(
            () => Future<void>.delayed(const Duration(milliseconds: 10)));
        await tester.pump();
      }
    }

    testWidgets('the screen shows the banner and button to a guest',
        (tester) async {
      await pumpScreen(tester, AuthNotifier(AuthService()));
      expect(find.byType(AnonBanner), findsOneWidget);
      expect(find.text('Create your own trip'), findsOneWidget);
      await tester.pump(const Duration(seconds: 20));
    });

    testWidgets('the screen shows neither to a signed-in viewer',
        (tester) async {
      final auth = AuthNotifier(AuthService())
        ..updateUser({
          'id': '7',
          'email': 'a@example.com',
          'display_name': 'A',
          'avatar_url': '',
          'auth_provider': 'local',
        });
      await pumpScreen(tester, auth);
      expect(find.byType(ViewOnlyBanner), findsOneWidget);
      expect(find.byType(AnonBanner), findsNothing);
      expect(find.text('Create your own trip'), findsNothing);
      await tester.pump(const Duration(seconds: 20));
    });
  });
}
