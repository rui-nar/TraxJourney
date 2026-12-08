/// Whose limit a refusal is about, the video limits, and the owner dialog
/// (#716).
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';
import 'package:traxjourney_client/src/billing/owner_limit_dialog.dart';
import 'package:traxjourney_client/src/billing/plan_picker.dart';
import 'package:traxjourney_client/src/billing/upgrade_sheet.dart';

import '../helpers/signed_in.dart';

Map<String, dynamic> _body({Map<String, dynamic> extra = const {}}) => {
      'detail': 'Your plan covers 3 trips.',
      'code': 'quota_exceeded',
      'resource': 'projects',
      'plan': 'free',
      'limit': 3,
      'used': 5,
      'needed': 6,
      ...extra,
    };

QuotaError _error(String resource,
        {int? limit = 3, int used = 5, int? accountId = 99}) =>
    QuotaError(
      resource: resource,
      plan: 'free',
      detail: 'Your plan covers things. Upgrade now.',
      limit: limit,
      used: used,
      accountId: accountId,
    );

PlanInfo _plan(String id, {int? height, int? videos}) =>
    PlanInfo(
      id: id,
      name: id,
      priceLabel: '€x',
      features: const [],
      limits: PlanLimits(maxVideoHeight: height, maxVideosPerMonth: videos),
    );

Future<void> _open(WidgetTester tester, QuotaError error) async {
  await tester.pumpWidget(MaterialApp(
    home: Scaffold(
      body: Builder(
        builder: (context) => ElevatedButton(
          onPressed: () => showUpgradeSheet(context, error),
          child: const Text('go'),
        ),
      ),
    ),
  ));
  await tester.tap(find.text('go'));
  await tester.pumpAndSettle();
}

void main() {
  group('QuotaError account_id', () {
    test('parsed from an exception', () {
      final q = QuotaError.fromApiException(
          ApiException(402, jsonEncode(_body(extra: {'account_id': 12}))));
      expect(q!.accountId, 12);
    });

    test('absent from an older server', () {
      final q =
          QuotaError.fromApiException(ApiException(402, jsonEncode(_body())));
      expect(q!.accountId, isNull);
    });

    test('fromJson parses a summary quota like a 402 body', () {
      final q = QuotaError.fromJson(_body(extra: {'account_id': 7}));
      expect(q.accountId, 7);
      expect(q.resource, 'projects');
      expect(q.limit, 3);
      expect(q.needed, 6);
    });

    test('isOwnAccount: absent, equal, different', () {
      expect(_error('projects', accountId: null).isOwnAccount(1), isTrue);
      expect(_error('projects', accountId: 1).isOwnAccount(1), isTrue);
      expect(_error('projects', accountId: 2).isOwnAccount(1), isFalse);
    });
  });

  group('ownerLimitLine', () {
    test('each resource gets a neutral line', () {
      expect(ownerLimitLine(_error('projects')),
          'Their plan covers 3 trips; the account has 5.');
      expect(ownerLimitLine(_error('projects', limit: 1, used: 2)),
          'Their plan covers 1 trip; the account has 2.');
      expect(ownerLimitLine(_error('storage')),
          "Their plan's photo storage is full.");
      expect(ownerLimitLine(_error('trip_days', limit: 100)),
          'Their plan covers trips of up to 100 days.');
      expect(ownerLimitLine(_error('videos', limit: 2)),
          'Their plan covers 2 videos a month.');
      expect(ownerLimitLine(_error('video_height', limit: 720)),
          'Their plan covers videos up to 720p.');
    });

    test('an unknown resource, or a missing limit, falls back', () {
      expect(ownerLimitLine(_error('widgets')),
          'A limit of their plan has been reached.');
      expect(ownerLimitLine(_error('projects', limit: null)),
          'A limit of their plan has been reached.');
    });

    test('none says "your plan"', () {
      for (final r in [
        'projects', 'storage', 'trip_days', 'videos', 'video_height', 'x',
      ]) {
        expect(ownerLimitLine(_error(r)).toLowerCase(),
            isNot(contains('your plan')));
      }
    });
  });

  group('video limits', () {
    test('PlanLimits parses them', () {
      final l = PlanLimits.fromJson(
          {'max_videos_per_month': 4, 'max_video_height': 1080});
      expect(l.maxVideosPerMonth, 4);
      expect(l.maxVideoHeight, 1080);
      expect(PlanLimits.fromJson(const {}).maxVideoHeight, isNull);
    });

    test('covers: with limits', () {
      const l = PlanLimits(maxVideosPerMonth: 4, maxVideoHeight: 720);
      expect(l.covers('videos', 4), isTrue);
      expect(l.covers('videos', 5), isFalse);
      expect(l.covers('video_height', 720), isTrue);
      expect(l.covers('video_height', 1080), isFalse);
    });

    test('covers: without limits means unlimited', () {
      const l = PlanLimits();
      expect(l.covers('videos', 999), isTrue);
      expect(l.covers('video_height', 2160), isTrue);
    });

    test('cheapest plan covering a 1080p refusal on Free', () {
      final plans = [
        _plan('free', height: 720),
        _plan('tier_1', height: 720),
        _plan('tier_2', height: 1080),
        _plan('tier_3', height: null),
      ];
      expect(
          cheapestPlanCovering(plans, 'video_height', 1080,
                  strongerThan: 'free')!
              .id,
          'tier_2');
    });
  });

  group('showUpgradeSheet', () {
    tearDown(() => api.clearToken());

    testWidgets("another account's refusal shows the owner dialog only",
        (tester) async {
      api.setToken(fakeJwt(sub: 1));
      await _open(tester, _error('projects', accountId: 2));
      expect(find.text('This trip’s owner has reached a limit of their plan. '
          'Only they can change it.'), findsOneWidget);
      expect(find.text('Their plan covers 3 trips; the account has 5.'),
          findsOneWidget);
      expect(find.textContaining('Upgrade now'), findsNothing);
      expect(find.byType(PlanPicker), findsNothing);
    });

    testWidgets('the signed-in account gets the picker', (tester) async {
      api.setToken(fakeJwt(sub: 1));
      await _open(tester, _error('projects', accountId: 1));
      expect(find.byType(PlanPicker), findsOneWidget);
      expect(find.text('Trip owner’s limit'), findsNothing);
    });

    testWidgets('an absent account id gets the picker', (tester) async {
      api.setToken(fakeJwt(sub: 1));
      await _open(tester, _error('projects', accountId: null));
      expect(find.byType(PlanPicker), findsOneWidget);
    });

    testWidgets('returns false for the owner dialog', (tester) async {
      api.setToken(fakeJwt(sub: 1));
      bool? result;
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: Builder(
            builder: (context) => ElevatedButton(
              onPressed: () async => result =
                  await showUpgradeSheet(context, _error('storage', accountId: 2)),
              child: const Text('go'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('go'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('OK'));
      await tester.pumpAndSettle();
      expect(result, isFalse);
    });
  });
}
