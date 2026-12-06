// Tests for the minimum-client-version gate (Decision 15 of
// docs/plans/CLIENT_STATE_MAP_PLAN.md): the pure comparison, and the blocking screen
// (native) / non-dismissable bar (web) VersionGate shows below the minimum.

import 'dart:convert';

import 'package:flutter/foundation.dart'
    show TargetPlatform, debugDefaultTargetPlatformOverride;
import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/core/app_version.dart';
import 'package:traxjourney_client/src/core/version_gate.dart';

import '../helpers/fake_url_launcher.dart';

void _stubApi(String version, String? minimum) {
  final original = api;
  api = ApiClient(
    baseUrl: 'http://trax.example.com',
    httpClient: MockClient((req) async => http.Response(
        jsonEncode({
          'version': version,
          'min_client_version': ?minimum,
        }),
        200)),
  );
  addTearDown(() {
    api = original;
    serverVersion.value = null;
  });
}

Future<void> _pump(WidgetTester tester,
    {required String client, required bool isWeb}) async {
  await tester.pumpWidget(MaterialApp(
    home: VersionGate(
      clientVersion: client,
      isWeb: isWeb,
      child: const Scaffold(body: Text('app body')),
    ),
  ));
  await tester.pump();
  await tester.pump();
}

void main() {
  group('isBelowMinimum', () {
    test('older client is below', () {
      expect(isBelowMinimum('v0.9.0', '0.10.0'), isTrue);
      expect(isBelowMinimum('1.2.3', '1.2.4'), isTrue);
      expect(isBelowMinimum('0.99.99', '1.0.0'), isTrue);
    });

    test('comparison is numeric, not textual', () {
      expect(isBelowMinimum('0.10.0', '0.9.0'), isFalse);
      expect(isBelowMinimum('0.9.0', '0.10.0'), isTrue);
    });

    test('equal versions are not below', () {
      expect(isBelowMinimum('1.1.0', '1.1.0'), isFalse);
      expect(isBelowMinimum('v1.1.0', '1.1.0'), isFalse);
    });

    test('the default minimum 0.0.0 blocks nobody', () {
      expect(isBelowMinimum('0.0.1', '0.0.0'), isFalse);
      expect(isBelowMinimum('v0.50.0', '0.0.0'), isFalse);
      expect(isBelowMinimum('dev', '0.0.0'), isFalse);
    });

    test('dev, empty and unparsable values never block', () {
      expect(isBelowMinimum('dev', '9.9.9'), isFalse);
      expect(isBelowMinimum('', '9.9.9'), isFalse);
      expect(isBelowMinimum('v1.0.0', ''), isFalse);
      expect(isBelowMinimum('v1.0.0', 'dev'), isFalse);
      expect(isBelowMinimum('banana', '1.0.0'), isFalse);
      expect(isBelowMinimum('1.0', '2.0.0'), isFalse);
    });
  });

  group('updateUrls (#634)', () {
    test('Android: Play Store app, then the web listing', () {
      expect(updateUrls(TargetPlatform.android).map((u) => u.toString()), [
        'market://details?id=com.traxjourney.app',
        'https://play.google.com/store/apps/details?id=com.traxjourney.app',
      ]);
    });

    test('iOS: App Store app, then its web page', () {
      expect(
          updateUrls(TargetPlatform.iOS, appStoreId: '1234567890')
              .map((u) => u.toString()),
          [
            'itms-apps://apps.apple.com/app/id1234567890',
            'https://apps.apple.com/app/id1234567890',
          ]);
    });

    test('iOS before the App Store id is known: an App Store search', () {
      expect(updateUrls(TargetPlatform.iOS, appStoreId: '').single.toString(),
          'https://apps.apple.com/search?term=TraxJourney');
    });

    test('the APK link is offered on Android only', () {
      expect(apkUpdateUrl(TargetPlatform.android).toString(),
          'https://github.com/rui-nar/TraxJourney/releases/latest');
      expect(apkUpdateUrl(TargetPlatform.iOS), isNull);
      expect(apkUpdateUrl(TargetPlatform.linux), isNull);
    });

    test('desktop builds: the latest GitHub release', () {
      for (final platform in [
        TargetPlatform.linux,
        TargetPlatform.macOS,
        TargetPlatform.windows,
        TargetPlatform.fuchsia,
      ]) {
        expect(updateUrls(platform).single.toString(),
            'https://github.com/rui-nar/TraxJourney/releases/latest');
      }
    });
  });

  group('VersionGate minimum', () {
    testWidgets('native below the minimum shows the update screen',
        (tester) async {
      final launcher = installFakeUrlLauncher();
      _stubApi('v1.2.0', '1.1.0');

      await _pump(tester, client: 'v1.0.0', isWeb: false);

      expect(find.text('Update required'), findsOneWidget);
      expect(find.text('app body'), findsNothing);

      // flutter_test runs as Android: the Play Store opens, nothing else.
      await tester.tap(find.text('Get the update'));
      await tester.pump();
      expect(launcher.launched, ['market://details?id=com.traxjourney.app']);
    });

    testWidgets('without the Play Store, the web listing opens instead',
        (tester) async {
      final launcher = installFakeUrlLauncher()
        ..refused.add('market://details?id=com.traxjourney.app');
      _stubApi('v1.2.0', '1.1.0');

      await _pump(tester, client: 'v1.0.0', isWeb: false);
      await tester.tap(find.text('Get the update'));
      await tester.pump();

      expect(launcher.launched, [
        'market://details?id=com.traxjourney.app',
        'https://play.google.com/store/apps/details?id=com.traxjourney.app',
      ]);
    });

    testWidgets('on iOS the App Store opens', (tester) async {
      debugDefaultTargetPlatformOverride = TargetPlatform.iOS;
      addTearDown(() => debugDefaultTargetPlatformOverride = null);
      final launcher = installFakeUrlLauncher();
      _stubApi('v1.2.0', '1.1.0');

      await _pump(tester, client: 'v1.0.0', isWeb: false);
      await tester.tap(find.text('Get the update'));
      await tester.pump();
      debugDefaultTargetPlatformOverride = null;

      // Whether or not kAppStoreId is filled in yet (R1-1 of the #634 review).
      expect(launcher.launched, [updateUrls(TargetPlatform.iOS).first.toString()]);
      expect(Uri.parse(launcher.launched.single).host, 'apps.apple.com',
          reason: 'never the GitHub release page, which iOS cannot install');
      expect(find.text('Or download the APK'), findsNothing);
    });

    testWidgets('on Android the APK stays one tap away', (tester) async {
      final launcher = installFakeUrlLauncher();
      _stubApi('v1.2.0', '1.1.0');

      await _pump(tester, client: 'v1.0.0', isWeb: false);
      await tester.tap(find.text('Or download the APK'));
      await tester.pump();

      expect(launcher.launched,
          ['https://github.com/rui-nar/TraxJourney/releases/latest']);
    });

    testWidgets('web below the minimum shows the bar over the app',
        (tester) async {
      _stubApi('v1.0.0', '1.1.0');

      await _pump(tester, client: 'v1.0.0', isWeb: true);

      expect(find.textContaining('no longer supported'), findsOneWidget);
      expect(find.text('Reload'), findsOneWidget);
      expect(find.text('app body'), findsOneWidget);
      expect(find.text('Update required'), findsNothing);
    });

    testWidgets('at the minimum shows nothing', (tester) async {
      _stubApi('v1.1.0', '1.1.0');

      await _pump(tester, client: 'v1.1.0', isWeb: false);
      expect(find.text('Update required'), findsNothing);
      expect(find.text('app body'), findsOneWidget);

      await _pump(tester, client: 'v1.1.0', isWeb: true);
      expect(find.textContaining('no longer supported'), findsNothing);
      expect(find.text('Reload'), findsNothing);
    });

    testWidgets('a server without the field blocks nobody', (tester) async {
      _stubApi('v1.2.0', null);

      await _pump(tester, client: 'v0.1.0', isWeb: false);

      expect(find.text('Update required'), findsNothing);
      expect(find.text('app body'), findsOneWidget);
    });

    testWidgets('resuming re-checks and picks up a raised minimum',
        (tester) async {
      var minimum = '0.0.0';
      final original = api;
      api = ApiClient(
        baseUrl: 'http://trax.example.com',
        httpClient: MockClient((req) async => http.Response(
            jsonEncode({'version': 'v1.2.0', 'min_client_version': minimum}),
            200)),
      );
      addTearDown(() {
        api = original;
        serverVersion.value = null;
      });

      await _pump(tester, client: 'v1.0.0', isWeb: false);
      expect(find.text('Update required'), findsNothing);

      minimum = '1.1.0';
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await tester.pump();
      await tester.pump();

      expect(find.text('Update required'), findsOneWidget);
    });
  });
}
