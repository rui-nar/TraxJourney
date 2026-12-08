import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/core/store_review.dart';

class _FakePrompter implements ReviewPrompter {
  _FakePrompter({this.available = true, this.throwOnRequest = false});

  final bool available;
  final bool throwOnRequest;
  int requests = 0;

  @override
  Future<bool> isAvailable() async => available;

  @override
  Future<void> request() async {
    if (throwOnRequest) throw Exception('store down');
    requests++;
  }
}

const _kPrefKey = 'store_review_last_asked_version';

void main() {
  group('shouldAskForReview', () {
    test('first time asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: null,
              isMobileStorePlatform: true),
          isTrue);
    });

    test('same feature release does not ask again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: '1.2',
              isMobileStorePlatform: true),
          isFalse);
    });

    test('a new feature release asks again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.3.0',
              lastAskedVersion: '1.2',
              isMobileStorePlatform: true),
          isTrue);
    });

    test('a patch bump does not ask again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.7',
              lastAskedVersion: '1.2',
              isMobileStorePlatform: true),
          isFalse);
    });

    test('a major bump asks again', () {
      expect(
          shouldAskForReview(
              appVersion: 'v2.0.0',
              lastAskedVersion: '1.2',
              isMobileStorePlatform: true),
          isTrue);
    });

    test('an unparseable version never asks', () {
      for (final v in ['', 'banana', 'v1', 'v1.x.0', '1.2-beta']) {
        expect(
            shouldAskForReview(
                appVersion: v,
                lastAskedVersion: null,
                isMobileStorePlatform: true),
            isFalse,
            reason: v);
      }
    });

    test('the key is x.y, with or without the v prefix', () {
      expect(reviewVersionKey('v0.56.1'), '0.56');
      expect(reviewVersionKey('0.56.0'), '0.56');
      expect(reviewVersionKey('v0.56'), '0.56');
      expect(reviewVersionKey('dev'), isNull);
    });

    test('a dev build never asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'dev',
              lastAskedVersion: null,
              isMobileStorePlatform: true),
          isFalse);
    });

    test('a platform other than Android and iOS never asks', () {
      expect(
          shouldAskForReview(
              appVersion: 'v1.2.0',
              lastAskedVersion: null,
              isMobileStorePlatform: false),
          isFalse);
    });
  });

  group('StoreReview.maybeAsk', () {
    setUp(() => SharedPreferences.setMockInitialValues({}));

    StoreReview service(_FakePrompter prompter,
            {bool mobile = true, String version = 'v1.2.0'}) =>
        StoreReview(
            prompter: prompter,
            isMobileStorePlatform: mobile,
            appVersion: version);

    Future<String?> recorded() async =>
        (await SharedPreferences.getInstance()).getString(_kPrefKey);

    test('asks once and records the version', () async {
      final prompter = _FakePrompter();
      final s = service(prompter);
      await s.maybeAsk();
      expect(prompter.requests, 1);
      expect(await recorded(), '1.2');

      await s.maybeAsk();
      expect(prompter.requests, 1);
    });

    test('asks again for a new version', () async {
      final prompter = _FakePrompter();
      await service(prompter).maybeAsk();
      await service(prompter, version: 'v1.3.0').maybeAsk();
      expect(prompter.requests, 2);
      expect(await recorded(), '1.3');
    });

    test('does not ask again for a patch release', () async {
      final prompter = _FakePrompter();
      await service(prompter).maybeAsk();
      await service(prompter, version: 'v1.2.1').maybeAsk();
      expect(prompter.requests, 1);
    });

    test('unavailable: not asked and not recorded', () async {
      final prompter = _FakePrompter(available: false);
      await service(prompter).maybeAsk();
      expect(prompter.requests, 0);
      expect(await recorded(), isNull);
    });

    test('a prompter that throws: nothing escapes, nothing is recorded',
        () async {
      final prompter = _FakePrompter(throwOnRequest: true);
      await service(prompter).maybeAsk();
      expect(await recorded(), isNull);
    });

    test('a dev build or a non-store platform does nothing', () async {
      final prompter = _FakePrompter();
      await service(prompter, version: 'dev').maybeAsk();
      await service(prompter, mobile: false).maybeAsk();
      expect(prompter.requests, 0);
      expect(await recorded(), isNull);
    });
  });
}
