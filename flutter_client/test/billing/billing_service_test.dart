/// Billing parsing and requests (issue #121).
///
/// The rules worth pinning down are the defensive ones: a missing field must
/// not crash the settings screen, and only a genuine quota refusal may be
/// turned into an upgrade prompt.
library;

import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:traxjourney_client/src/api/client.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';

BillingService _service(MockClient mock) =>
    BillingService(ApiClient(baseUrl: '', httpClient: mock));

void main() {
  group('BillingStatus.fromJson', () {
    test('reads plan, limits and usage', () {
      final status = BillingStatus.fromJson({
        'billing_enabled': true,
        'quotas_enforced': true,
        'plan': 'cloud',
        'status': 'active',
        'cancel_at_period_end': false,
        'current_period_end': 1893456000.0,
        'admin_override': false,
        'limits': {'max_projects': null, 'max_storage_bytes': 1000},
        'usage': {'projects': 3, 'storage_bytes': 250},
      });
      expect(status.isPaid, isTrue);
      expect(status.limits.maxProjects, isNull);
      expect(status.limits.maxStorageBytes, 1000);
      expect(status.projects, 3);
      expect(status.storageFraction, 0.25);
    });

    test('an empty payload does not throw', () {
      final status = BillingStatus.fromJson({});
      expect(status.billingEnabled, isFalse);
      expect(status.plan, 'free');
      expect(status.projects, 0);
    });

    test('unlimited storage has no fraction to render', () {
      final status = BillingStatus.fromJson({
        'limits': {'max_storage_bytes': null},
        'usage': {'storage_bytes': 999},
      });
      expect(status.storageFraction, isNull);
    });

    test('usage past the limit clamps to a full bar', () {
      final status = BillingStatus.fromJson({
        'limits': {'max_storage_bytes': 100},
        'usage': {'storage_bytes': 500},
      });
      expect(status.storageFraction, 1.0);
    });

    test('reads the trip-day limit and the plan name', () {
      final status = BillingStatus.fromJson({
        'plan': 'tier_2',
        'plan_name': 'Tier 2',
        'limits': {'max_trip_days': 365},
      });
      expect(status.planName, 'Tier 2');
      expect(status.limits.maxTripDays, 365);
      expect(status.isPaid, isTrue);
    });

    test('any tier counts as paid, free does not', () {
      expect(BillingStatus.fromJson({'plan': 'tier_1'}).isPaid, isTrue);
      expect(BillingStatus.fromJson({'plan': 'free'}).isPaid, isFalse);
    });

    test('canManage is false before the first purchase', () {
      expect(BillingStatus.fromJson({'status': 'none'}).canManage, isFalse);
      expect(BillingStatus.fromJson({'status': 'canceled'}).canManage, isTrue);
    });
  });

  group('BillingStatus.fromJson store fields (#581)', () {
    test('reads the stores, the subscriptions and the account token', () {
      final status = BillingStatus.fromJson({
        'billing_enabled': true,
        'plan': 'tier_2',
        'status': 'active',
        'store': 'app_store',
        'subscriptions': [
          {
            'store': 'app_store',
            'plan': 'tier_2',
            'plan_name': 'Tier 2',
            'status': 'active',
            'current_period_end': 1893456000.0,
            'cancel_at_period_end': false,
            'pending_plan': 'tier_1',
            'pending_plan_at': 1893456000.0,
            'product_id': 'traxjourney.tier_2.monthly',
          },
          {
            'store': 'stripe',
            'plan': 'tier_1',
            'plan_name': 'Tier 1',
            'status': 'active',
            'current_period_end': 1893000000,
            'cancel_at_period_end': true,
            'pending_plan': '',
            'pending_plan_at': 0,
            'product_id': 'tier_1_monthly',
          },
        ],
        'duplicate': true,
        'purchase_channels': ['stripe', 'app_store'],
        'store_account_token': '3f0c2a52-1d4e-4c8e-9a51-0e7f9b1c2d3e',
        'portal_available': true,
      });

      expect(status.store, 'app_store');
      expect(status.duplicate, isTrue);
      expect(status.purchaseChannels, ['stripe', 'app_store']);
      expect(status.storeAccountToken, '3f0c2a52-1d4e-4c8e-9a51-0e7f9b1c2d3e');
      expect(status.portalAvailable, isTrue);
      expect(status.subscriptions, hasLength(2));
      final apple = status.subscriptions.first;
      expect(apple.store, 'app_store');
      expect(apple.plan, 'tier_2');
      expect(apple.planName, 'Tier 2');
      expect(apple.status, 'active');
      expect(apple.currentPeriodEnd, 1893456000.0);
      expect(apple.cancelAtPeriodEnd, isFalse);
      expect(apple.pendingPlan, 'tier_1');
      expect(apple.pendingPlanAt, 1893456000.0);
      expect(apple.productId, 'traxjourney.tier_2.monthly');
      expect(status.subscriptions.last.cancelAtPeriodEnd, isTrue);
      expect(status.subscriptions.last.currentPeriodEnd, 1893000000.0);
    });

    test('portal_available false is taken as said, whatever the status', () {
      final status = BillingStatus.fromJson(
          {'status': 'canceled', 'portal_available': false});
      expect(status.portalAvailable, isFalse);
    });

    test('an older server without them parses to defaults', () {
      final status = BillingStatus.fromJson({
        'billing_enabled': true,
        'plan': 'tier_1',
        'status': 'active',
      });
      expect(status.store, '');
      expect(status.subscriptions, isEmpty);
      expect(status.duplicate, isFalse);
      expect(status.storeAccountToken, '');
      // It sold through Stripe alone, and opened the portal for any account
      // that had bought once.
      expect(status.purchaseChannels, ['stripe']);
      expect(status.portalAvailable, isTrue);
    });

    test('an older server with billing off offers no channel and no portal',
        () {
      final status = BillingStatus.fromJson({});
      expect(status.purchaseChannels, isEmpty);
      expect(status.portalAvailable, isFalse);
      expect(status.subscriptions, isEmpty);
    });

    test('a subscription entry with missing fields does not throw', () {
      final status = BillingStatus.fromJson({
        'subscriptions': [
          {'store': 'play'},
        ],
      });
      final play = status.subscriptions.single;
      expect(play.store, 'play');
      expect(play.plan, 'free');
      expect(play.status, 'none');
      expect(play.currentPeriodEnd, 0);
      expect(play.productId, '');
    });
  });

  group('PlanInfo.fromJson store products (#581)', () {
    test('reads each store product id', () {
      final plan = PlanInfo.fromJson({
        'id': 'tier_1',
        'store_products': {
          'app_store': 'traxjourney.tier_1.monthly',
          'play': 'traxjourney.tier_1',
        },
      });
      expect(plan.storeProducts, {
        'app_store': 'traxjourney.tier_1.monthly',
        'play': 'traxjourney.tier_1',
      });
    });

    test('an older server without them has none', () {
      expect(PlanInfo.fromJson({'id': 'tier_1'}).storeProducts, isEmpty);
    });
  });

  group('PlanInfo.fromJson purchasable', () {
    test('reads the flag the server sends', () {
      expect(PlanInfo.fromJson({'id': 'tier_1', 'purchasable': true}).purchasable,
          isTrue);
    });

    test('an older server without the field reads as not for sale', () {
      expect(PlanInfo.fromJson({'id': 'tier_1'}).purchasable, isFalse);
    });
  });

  group('PlanLimits.covers', () {
    const limits = PlanLimits(
        maxProjects: 2, maxStorageBytes: 1000, maxTripDays: 100);

    test('within the limit', () {
      expect(limits.covers('trip_days', 100), isTrue);
      expect(limits.covers('projects', 2), isTrue);
    });

    test('past the limit', () {
      expect(limits.covers('trip_days', 101), isFalse);
      expect(limits.covers('storage', 1001), isFalse);
    });

    test('an unlimited limit covers anything', () {
      expect(const PlanLimits().covers('trip_days', 99999), isTrue);
    });

    test('an unknown resource is not a limit', () {
      expect(limits.covers('bananas', 99999), isTrue);
    });
  });

  group('BillingStatus trial fields (#718)', () {
    const trial = {'plan': 'tier_2', 'plan_name': 'Tier 2', 'ends_at': 1893456000};

    test('reads the trial, the pause and the subscribed plan', () {
      final s = BillingStatus.fromJson({
        'plan': 'tier_2',
        'status': 'none',
        'trial': trial,
        'trial_grants_plan': true,
        'trial_ended_at': 0,
        'over_plan': true,
        'over_plan_reasons': ['projects', 'storage'],
        'subscribed_plan': 'free',
      });
      expect(s.trial!.plan, 'tier_2');
      expect(s.trial!.label, 'Tier 2');
      expect(s.trial!.endsAt, 1893456000);
      expect(s.trialGrantsPlan, isTrue);
      expect(s.overPlan, isTrue);
      expect(s.overPlanReasons, ['projects', 'storage']);
      expect(s.subscribedPlan, 'free');
    });

    test('an ended trial is remembered by its date', () {
      final s = BillingStatus.fromJson(
          {'plan': 'free', 'trial': null, 'trial_ended_at': 1700000000.5});
      expect(s.trial, isNull);
      expect(s.trialEndedAt, 1700000000.5);
    });

    test('an older server that sends none of it reads as before', () {
      final s = BillingStatus.fromJson({'plan': 'tier_1', 'status': 'active'});
      expect(s.trial, isNull);
      expect(s.trialGrantsPlan, isFalse);
      expect(s.trialEndedAt, 0);
      expect(s.overPlan, isFalse);
      expect(s.overPlanReasons, isEmpty);
      expect(s.subscribedPlan, 'tier_1');
      expect(s.currentForPurchase, 'tier_1');
    });

    test('brand_mark_removable is read as sent, null when absent', () {
      bool? read(Map<String, dynamic> j) =>
          BillingStatus.fromJson({'plan': 'free', ...j}).brandMarkRemovable;
      expect(read({'brand_mark_removable': true}), isTrue);
      expect(read({'brand_mark_removable': false}), isFalse);
      expect(read({}), isNull);
    });

    test('isPaid in the four combinations of trial and subscription', () {
      bool paid(bool trialGrants, String status, String plan) =>
          BillingStatus.fromJson({
            'plan': plan,
            'status': status,
            'trial_grants_plan': trialGrants,
          }).isPaid;
      // No trial, no subscription.
      expect(paid(false, 'none', 'free'), isFalse);
      // No trial, subscribed.
      expect(paid(false, 'active', 'tier_1'), isTrue);
      // Trial only: the plan is not paid for.
      expect(paid(true, 'none', 'tier_2'), isFalse);
      // Trial and a subscription weaker than it.
      expect(paid(true, 'active', 'tier_2'), isTrue);
    });

    test('an admin grant is still paid-for and current', () {
      final s = BillingStatus.fromJson(
          {'plan': 'tier_3', 'status': 'none', 'admin_override': true});
      expect(s.isPaid, isTrue);
      expect(s.currentForPurchase, 'tier_3');
    });

    test('during a trial the current plan for purchase is the subscribed one',
        () {
      expect(
          BillingStatus.fromJson({
            'plan': 'tier_2',
            'trial_grants_plan': true,
            'subscribed_plan': 'free',
          }).currentForPurchase,
          '');
      expect(
          BillingStatus.fromJson({
            'plan': 'tier_2',
            'status': 'active',
            'trial_grants_plan': true,
            'subscribed_plan': 'tier_1',
          }).currentForPurchase,
          'tier_1');
    });
  });

  group('QuotaError subscribed (#718)', () {
    QuotaError? parse(Map<String, dynamic> extra) =>
        QuotaError.fromApiException(ApiException(
            402,
            jsonEncode({
              'detail': 'x',
              'code': 'quota_exceeded',
              'resource': 'projects',
              'plan': 'tier_2',
              ...extra,
            })));

    test('is read when the server sends it', () {
      expect(parse({'subscribed': true})!.subscribed, isTrue);
      expect(parse({'subscribed': false})!.subscribed, isFalse);
    });

    test('is null when it is absent', () {
      expect(parse({})!.subscribed, isNull);
    });
  });

  group('QuotaError.fromApiException', () {
    test('parses a 402 quota refusal', () {
      final quota = QuotaError.fromApiException(ApiException(402, jsonEncode({
        'detail': 'Your plan includes 1 trip.',
        'code': 'quota_exceeded',
        'resource': 'projects',
        'plan': 'free',
        'limit': 1,
        'used': 1,
        'needed': 2,
      })));
      expect(quota, isNotNull);
      expect(quota!.resource, 'projects');
      expect(quota.limit, 1);
      expect(quota.detail, 'Your plan includes 1 trip.');
      expect(quota.needed, 2);
    });

    test('ignores other status codes', () {
      expect(QuotaError.fromApiException(ApiException(409, '{}')), isNull);
    });

    test('ignores a 402 that is not a quota refusal', () {
      final body = jsonEncode({'detail': 'card declined'});
      expect(QuotaError.fromApiException(ApiException(402, body)), isNull);
    });

    test('a malformed body does not throw', () {
      expect(QuotaError.fromApiException(ApiException(402, 'not json')), isNull);
    });
  });

  group('BillingService', () {
    test('verifyAppStore() posts the signed transaction and reads /me',
        () async {
      late http.Request request;
      final mock = MockClient((req) async {
        request = req;
        return http.Response(
            jsonEncode({
              'billing_enabled': true,
              'plan': 'tier_1',
              'store': 'app_store',
            }),
            200);
      });
      final status = await _service(mock).verifyAppStore('a.b.c');
      expect(request.method, 'POST');
      expect(request.url.path, '/api/billing/app-store/transactions');
      expect(jsonDecode(request.body), {'signed_transaction': 'a.b.c'});
      expect(status.plan, 'tier_1');
      expect(status.store, 'app_store');
    });

    test('verifyPlay() posts the product and the purchase token', () async {
      late http.Request request;
      final mock = MockClient((req) async {
        request = req;
        return http.Response(
            jsonEncode({'billing_enabled': true, 'plan': 'tier_3'}), 200);
      });
      final status =
          await _service(mock).verifyPlay('traxjourney.tier_3', 'tok');
      expect(request.url.path, '/api/billing/play/purchases');
      expect(jsonDecode(request.body),
          {'product_id': 'traxjourney.tier_3', 'purchase_token': 'tok'});
      expect(status.plan, 'tier_3');
    });

    test('a refused verification surfaces as ApiException', () async {
      final mock = MockClient((req) async => http.Response(
          jsonEncode({'detail': 'x', 'code': 'owned_by_other_account'}), 409));
      expect(_service(mock).verifyAppStore('a.b.c'),
          throwsA(isA<ApiException>()
              .having((e) => e.statusCode, 'statusCode', 409)));
    });

    test('status() reads /api/billing/me', () async {
      late String path;
      final mock = MockClient((req) async {
        path = req.url.path;
        return http.Response(
            jsonEncode({'billing_enabled': true, 'plan': 'cloud'}), 200);
      });
      final status = await _service(mock).status();
      expect(path, '/api/billing/me');
      expect(status.plan, 'cloud');
    });

    test('checkoutUrl() names the tier being bought', () async {
      late Map<String, dynamic> body;
      final mock = MockClient((req) async {
        body = jsonDecode(req.body) as Map<String, dynamic>;
        return http.Response(jsonEncode({'url': 'https://pay.test/x'}), 200);
      });
      await _service(mock).checkoutUrl(plan: 'tier_2');
      expect(body['plan'], 'tier_2');
    });

    test('checkoutUrl() omits the plan when none was chosen', () async {
      late Map<String, dynamic> body;
      final mock = MockClient((req) async {
        body = jsonDecode(req.body) as Map<String, dynamic>;
        return http.Response(jsonEncode({'url': 'https://pay.test/x'}), 200);
      });
      await _service(mock).checkoutUrl();
      expect(body.containsKey('plan'), isFalse);
    });

    test('checkoutUrl() posts the return path and returns the url', () async {
      late Map<String, dynamic> body;
      final mock = MockClient((req) async {
        body = jsonDecode(req.body) as Map<String, dynamic>;
        return http.Response(jsonEncode({'url': 'https://pay.test/x'}), 200);
      });
      final url = await _service(mock).checkoutUrl(returnPath: '/projects');
      expect(body['return_path'], '/projects');
      expect(url, 'https://pay.test/x');
    });

    test('portalUrl() hits the portal endpoint', () async {
      late String path;
      final mock = MockClient((req) async {
        path = req.url.path;
        return http.Response(jsonEncode({'url': 'https://pay.test/p'}), 200);
      });
      await _service(mock).portalUrl();
      expect(path, '/api/billing/portal');
    });

    test('a 402 surfaces as an ApiException the caller can classify', () async {
      final mock = MockClient((req) async => http.Response(
          jsonEncode({'code': 'quota_exceeded', 'detail': 'full'}), 402));
      await expectLater(
        _service(mock).status(),
        throwsA(isA<ApiException>().having((e) => e.statusCode, 'status', 402)),
      );
    });

    test('plans() maps the catalogue, including a non-ASCII price', () async {
      // The server sends UTF-8; a price label with "€" in it must survive.
      final mock = MockClient((req) async => http.Response.bytes(
          utf8.encode(jsonEncode([
            {'id': 'free', 'name': 'Free', 'price_label': 'Free',
             'features': ['One trip']},
            {'id': 'tier_1', 'name': 'Tier 1', 'price_label': '€4 / month',
             'features': ['Unlimited trips'],
             'limits': {'max_trip_days': 100}},
          ])),
          200,
          headers: {'content-type': 'application/json; charset=utf-8'}));
      final plans = await _service(mock).plans();
      expect(plans.map((p) => p.id), ['free', 'tier_1']);
      expect(plans[1].priceLabel, '€4 / month');
      expect(plans[1].limits.maxTripDays, 100);
      expect(plans[0].features, ['One trip']);
      expect(plans[0].isFree, isTrue);
    });
  });

  group('formatBytes', () {
    test('bytes stay bytes', () => expect(formatBytes(512), '512 B'));
    test('kilobytes', () => expect(formatBytes(2048), '2.0 KB'));
    test('megabytes', () => expect(formatBytes(5 * 1024 * 1024), '5.0 MB'));
    test('drops the decimal once it stops mattering',
        () => expect(formatBytes(20 * 1024 * 1024), '20 MB'));
    test('gigabytes', () => expect(formatBytes(3 * 1024 * 1024 * 1024), '3.0 GB'));
  });
}
