/// The plan screens on three platforms (#581, D8, D9, D13).
///
/// The web sells through Stripe, iOS and Android through their own store, and
/// every platform says which store manages the plan and warns about a
/// duplicate. A phone never shows a Stripe URL, whatever the server reports.
///
/// Pumped under the real app theme throughout — see billing_section_test.dart.
library;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:traxjourney_client/src/billing/billing_section.dart';
import 'package:traxjourney_client/src/billing/billing_service.dart';
import 'package:traxjourney_client/src/billing/plan_screen.dart';
import 'package:traxjourney_client/src/billing/plan_widgets.dart';
import 'package:traxjourney_client/src/billing/purchase_sync.dart';
import 'package:traxjourney_client/src/billing/store_purchases.dart';
import 'package:traxjourney_client/src/billing/upgrade_sheet.dart';
import 'package:traxjourney_client/src/core/theme.dart';

import '../helpers/fake_url_launcher.dart';

const _mb = 1024 * 1024;

const _appleProducts = {
  'tier_1': 'traxjourney.tier_1.monthly',
  'tier_2': 'traxjourney.tier_2.monthly',
};
const _playProducts = {
  'tier_1': 'traxjourney.tier_1',
  'tier_2': 'traxjourney.tier_2',
};

PlanInfo _plan(String id, String name, String label, {bool paid = true}) =>
    PlanInfo(
      id: id,
      name: name,
      priceLabel: label,
      features: const [],
      purchasable: paid,
      storeProducts: paid
          ? {kAppStore: _appleProducts[id]!, kPlay: _playProducts[id]!}
          : const {},
    );

class _FakeBilling implements BillingService {
  // Withdrawal (issue #441) is not exercised here.
  @override
  Future<Withdrawal> withdrawalQuote() => throw UnimplementedError();
  @override
  Future<Withdrawal> withdraw() => throw UnimplementedError();

  final Map<String, dynamic> payload;
  final List<String> checkouts = [];
  final List<String> changes = [];
  int portalCalls = 0;

  _FakeBilling(this.payload);

  @override
  Future<BillingStatus> status() async => BillingStatus.fromJson(payload);

  @override
  Future<List<PlanInfo>> plans() async => [
        _plan('free', 'Free', 'Free', paid: false),
        _plan('tier_1', 'Tier 1', '€0.99 / month'),
        _plan('tier_2', 'Tier 2', '€3.99 / month'),
      ];

  @override
  Future<String> checkoutUrl({String? plan, String returnPath = kPlanRoute}) async {
    checkouts.add(plan ?? '');
    return 'https://pay.test/checkout/${plan ?? ''}';
  }

  @override
  Future<String> planChangeUrl({
    required String plan,
    String returnPath = kPlanRoute,
  }) async {
    changes.add(plan);
    return 'https://pay.test/change/$plan';
  }

  @override
  Future<String> urlToReach({
    required String plan,
    required bool subscribed,
    String returnPath = kPlanRoute,
  }) =>
      subscribed
          ? planChangeUrl(plan: plan, returnPath: returnPath)
          : checkoutUrl(plan: plan, returnPath: returnPath);

  @override
  Future<String> portalUrl({String returnPath = kPlanRoute}) async {
    portalCalls++;
    return 'https://pay.test/portal';
  }
}

Map<String, dynamic> _sub(
  String store,
  String plan, {
  String status = 'active',
  bool cancelAtPeriodEnd = false,
  String? productId,
}) =>
    {
      'store': store,
      'plan': plan,
      'plan_name': plan == 'tier_1' ? 'Tier 1' : 'Tier 2',
      'status': status,
      'cancel_at_period_end': cancelAtPeriodEnd,
      'product_id': productId ??
          switch (store) {
            kAppStore => _appleProducts[plan]!,
            kPlay => _playProducts[plan]!,
            _ => plan,
          },
    };

/// `/me` for an account: free unless [subs] say otherwise.
Map<String, dynamic> _me({
  List<Map<String, dynamic>> subs = const [],
  List<String> channels = const ['stripe'],
  bool duplicate = false,
  bool? portal,
  String? plan,
  bool withdrawalOpen = false,
}) {
  final governing = subs.isEmpty ? null : subs.first;
  return {
    'billing_enabled': true,
    'quotas_enforced': true,
    'plan': plan ?? governing?['plan'] ?? 'free',
    'plan_name': governing?['plan_name'] ?? 'Free',
    'status': governing?['status'] ?? 'none',
    'store': governing?['store'] ?? '',
    'subscriptions': subs,
    'duplicate': duplicate,
    'withdrawal_open': withdrawalOpen,
    'purchase_channels': channels,
    'store_account_token': 'token-1',
    if (portal != null) 'portal_available': portal,
    'limits': {
      'max_projects': 1,
      'max_storage_bytes': 500 * _mb,
      'max_trip_days': 10,
    },
    'usage': {'projects': 1, 'storage_bytes': 250 * _mb},
  };
}

FakeStorePurchases _store(String store) => FakeStorePurchases(
      store: store,
      catalogue: {
        for (final id in (store == kPlay ? _playProducts : _appleProducts)
            .values)
          id: StoreProduct(
            id: id,
            price: id.contains('tier_1') ? '€2.99' : '€5.99',
          ),
      },
    );

/// Runs the screens on a phone whose app sells through [store] — or, with
/// null, on the web, which has no store. The app's purchase sync is what says
/// which: it exists on iOS and Android only.
void _as(FakeStorePurchases? store) {
  final previous = purchaseSync;
  purchaseSync = store == null ? null : PurchaseSync(store);
  addTearDown(() {
    purchaseSync = previous;
    store?.close();
  });
}

void _surface(WidgetTester tester) {
  tester.view.physicalSize = const Size(800, 2400);
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
}

Future<void> _pumpPlan(
  WidgetTester tester,
  _FakeBilling billing, {
  List<String>? opened,
}) async {
  _surface(tester);
  await tester.pumpWidget(MaterialApp(
    theme: lightTheme,
    home: PlanScreen(
      key: UniqueKey(),
      service: billing,
      launcher: (url) async => opened?.add(url),
    ),
  ));
  await tester.pumpAndSettle();
}

void main() {
  group('purchase channel', () {
    testWidgets('ios_with_app_store_channel_shows_store_prices', (tester) async {
      final store = _store(kAppStore);
      _as(store);
      final billing = _FakeBilling(_me(channels: ['app_store']));
      await _pumpPlan(tester, billing);

      expect(find.text('€2.99 / month'), findsOneWidget);
      expect(find.text('€5.99 / month'), findsOneWidget);
      // Never our own price label on a store surface.
      expect(find.text('€0.99 / month'), findsNothing);
      expect(find.text('€3.99 / month'), findsNothing);

      await tester.tap(find.text('Choose Tier 1'));
      await tester.pumpAndSettle();
      expect(store.buys.single.productId, 'traxjourney.tier_1.monthly');
      expect(store.buys.single.applicationUserName, 'token-1');
      expect(billing.checkouts, isEmpty);
    });

    testWidgets('android_without_play_channel_shows_text_without_link',
        (tester) async {
      _as(_store(kPlay));
      final opened = <String>[];
      final billing = _FakeBilling(_me(channels: ['stripe', 'app_store']));
      await _pumpPlan(tester, billing, opened: opened);

      expect(find.text("Plans can't be bought in this app"), findsOneWidget);
      expect(find.textContaining('Choose'), findsNothing);
      expect(find.byType(TextButton), findsNothing);
      expect(find.byType(ElevatedButton), findsNothing);
      expect(find.textContaining('http'), findsNothing);
      expect(opened, isEmpty);
      expect(billing.checkouts, isEmpty);
    });

    testWidgets('web_stripe_unchanged', (tester) async {
      _as(null);
      final billing = _FakeBilling(_me());
      final opened = <String>[];
      await _pumpPlan(tester, billing, opened: opened);

      expect(find.text('€0.99 / month'), findsOneWidget);
      expect(find.text('Restore purchases'), findsNothing);
      await tester.tap(find.text('Choose Tier 2'));
      await tester.pumpAndSettle();
      expect(billing.checkouts, ['tier_2']);
      expect(opened, ['https://pay.test/checkout/tier_2']);
    });

    testWidgets('web_store_plan_shows_text_and_no_change_button',
        (tester) async {
      _as(null);
      final billing = _FakeBilling(_me(
        subs: [_sub(kAppStore, 'tier_1')],
        channels: ['stripe', 'app_store'],
      ));
      await _pumpPlan(tester, billing);

      expect(
          find.text(
              'Your plan is managed in the App Store on your iPhone or iPad.'),
          findsOneWidget);
      expect(find.textContaining('Choose'), findsNothing);
      expect(find.text('Cancel subscription'), findsNothing);
      expect(find.text('Manage subscription'), findsNothing);
      expect(billing.changes, isEmpty);
    });

    testWidgets('ios_stripe_plan_shows_text_without_link', (tester) async {
      _as(_store(kAppStore));
      final opened = <String>[];
      final billing = _FakeBilling(_me(
        subs: [_sub('stripe', 'tier_1')],
        channels: ['stripe', 'app_store'],
        portal: true,
      ));
      await _pumpPlan(tester, billing, opened: opened);

      expect(
          find.text(
              'Your plan is managed on the web. Sign in at traxjourney.com to change it.'),
          findsOneWidget);
      expect(find.text('Manage subscription'), findsNothing);
      expect(find.text('Manage billing'), findsNothing);
      expect(find.textContaining('Choose'), findsNothing);
      expect(find.textContaining('http'), findsNothing);
      expect(opened, isEmpty);
    });

    testWidgets('no_purchase_offered_while_live_elsewhere', (tester) async {
      final store = _store(kPlay);
      _as(store);
      final billing = _FakeBilling(_me(
        subs: [_sub(kAppStore, 'tier_1')],
        channels: ['play'],
      ));
      await _pumpPlan(tester, billing);

      expect(find.textContaining('Choose'), findsNothing);
      expect(find.text('Cancel subscription'), findsNothing);
      expect(
          find.text(
              'Your plan is managed in the App Store on your iPhone or iPad.'),
          findsOneWidget);
      expect(store.buys, isEmpty);
    });

    testWidgets('tier change on Play passes the replacement mode',
        (tester) async {
      final store = _store(kPlay);
      _as(store);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_1')],
            channels: ['play'],
          )));

      await tester.tap(find.text('Choose Tier 2'));
      await tester.pumpAndSettle();
      expect(store.buys.single.productId, 'traxjourney.tier_2');
      expect(store.buys.single.fromProductId, 'traxjourney.tier_1');
      expect(store.buys.single.change, TierChange.upgrade);
    });

    testWidgets('a downgrade on Play is a deferred change', (tester) async {
      final store = _store(kPlay);
      _as(store);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_2')],
            channels: ['play'],
          )));

      await tester.tap(find.text('Choose Tier 1'));
      await tester.pumpAndSettle();
      expect(store.buys.single.change, TierChange.downgrade);
    });
  });

  group('store account', () {
    testWidgets('restore_button_present_on_mobile', (tester) async {
      final store = _store(kAppStore);
      _as(store);
      await _pumpPlan(tester, _FakeBilling(_me(channels: ['app_store'])));

      expect(find.text('Restore purchases'), findsOneWidget);
      await tester.tap(find.text('Restore purchases'));
      await tester.pumpAndSettle();
      expect(store.restoreCalls, 1);
    });

    testWidgets('manage_opens_store_page_for_own_store', (tester) async {
      _as(_store(kAppStore));
      final opened = <String>[];
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kAppStore, 'tier_1')],
            channels: ['app_store'],
          )),
          opened: opened);
      await tester.tap(find.text('Manage subscription'));
      await tester.pumpAndSettle();
      expect(opened, ['https://apps.apple.com/account/subscriptions']);
    });

    testWidgets('manage_opens_store_page_for_own_store on Play',
        (tester) async {
      _as(_store(kPlay));
      final opened = <String>[];
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_1')],
            channels: ['play'],
          )),
          opened: opened);
      await tester.tap(find.text('Manage subscription'));
      await tester.pumpAndSettle();
      expect(opened, [
        'https://play.google.com/store/account/subscriptions'
            '?sku=traxjourney.tier_1&package=com.traxjourney.app',
      ]);
    });

    testWidgets('duplicate_banner_on_plan_page_and_settings_card',
        (tester) async {
      _as(_store(kPlay));
      final billing = _FakeBilling(_me(
        subs: [_sub(kPlay, 'tier_2'), _sub('stripe', 'tier_1')],
        channels: ['play'],
        duplicate: true,
      ));

      await _pumpPlan(tester, billing);
      expect(find.textContaining('You are paying twice'), findsOneWidget);
      expect(find.textContaining('on the web at traxjourney.com'),
          findsOneWidget);
      expect(find.textContaining('in Google Play on your Android device'),
          findsOneWidget);

      await tester.pumpWidget(MaterialApp(
        theme: lightTheme,
        home: Scaffold(
          body: BillingSection(service: billing, retryDelay: Duration.zero),
        ),
      ));
      await tester.pumpAndSettle();
      expect(find.textContaining('You are paying twice'), findsOneWidget);
    });

    testWidgets('no banner without a duplicate', (tester) async {
      _as(null);
      await _pumpPlan(
          tester, _FakeBilling(_me(subs: [_sub('stripe', 'tier_1')])));
      expect(find.textContaining('You are paying twice'), findsNothing);
    });
  });

  group('upsell', () {
    Future<void> openSheet(
      WidgetTester tester,
      _FakeBilling billing,
    ) async {
      _surface(tester);
      await tester.pumpWidget(MaterialApp(
        theme: lightTheme,
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => showUpgradeSheet(
                context,
                const QuotaError(
                  resource: 'projects',
                  plan: 'free',
                  detail: 'Your plan is full.',
                  limit: 1,
                  used: 1,
                  needed: 2,
                ),
                service: billing,
                launcher: (_) async {},
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('open'));
      await tester.pumpAndSettle();
    }

    testWidgets('upsell_uses_store_on_mobile', (tester) async {
      final store = _store(kAppStore);
      _as(store);
      final billing = _FakeBilling(_me(channels: ['app_store']));
      await openSheet(tester, billing);

      expect(find.text('€2.99 / month'), findsOneWidget);
      await tester.tap(find.text('Choose Tier 1'));
      await tester.pumpAndSettle();
      expect(store.buys.single.productId, 'traxjourney.tier_1.monthly');
      expect(billing.checkouts, isEmpty);
      expect(billing.changes, isEmpty);
    });

    testWidgets('upsell offers nothing on a phone the server cannot sell to',
        (tester) async {
      _as(_store(kPlay));
      final billing = _FakeBilling(_me(channels: ['stripe']));
      await openSheet(tester, billing);

      expect(find.text("Plans can't be bought in this app"), findsOneWidget);
      expect(find.textContaining('Choose'), findsNothing);
      expect(billing.checkouts, isEmpty);
    });
  });

  group('subscription disclosure', () {
    testWidgets('store_purchase_shows_subscription_terms_and_links',
        (tester) async {
      final launcher = installFakeUrlLauncher();
      _as(_store(kAppStore));
      final billing = _FakeBilling(_me(channels: ['app_store']));

      // The plan page.
      await _pumpPlan(tester, billing);
      expect(find.textContaining('renew every month until you cancel'),
          findsOneWidget);
      expect(find.text('Tier 1: €2.99 per month'), findsOneWidget);
      await tester.tap(find.text('Terms of Service'));
      await tester.tap(find.text('Privacy Policy'));
      await tester.pump();
      expect(launcher.launched.map((u) => Uri.parse(u).path),
          ['/terms', '/privacy']);

      // The upsell.
      launcher.launched.clear();
      await tester.pumpWidget(MaterialApp(
        theme: lightTheme,
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => showUpgradeSheet(
                context,
                const QuotaError(
                  resource: 'projects',
                  plan: 'free',
                  detail: 'Your plan is full.',
                  limit: 1,
                  used: 1,
                  needed: 2,
                ),
                service: billing,
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ));
      await tester.tap(find.text('open'));
      await tester.pumpAndSettle();
      expect(find.textContaining('renew every month until you cancel'),
          findsOneWidget);
      await tester.tap(find.text('Terms of Service'));
      await tester.pump();
      expect(launcher.launched.map((u) => Uri.parse(u).path), ['/terms']);
    });

    testWidgets('no disclosure where nothing is bought through a store',
        (tester) async {
      _as(null);
      await _pumpPlan(tester, _FakeBilling(_me()));
      expect(find.textContaining('renew every month'), findsNothing);
    });
  });

  group('Manage billing', () {
    testWidgets('manage_billing_follows_portal_available', (tester) async {
      _as(null);
      final subs = [_sub('stripe', 'tier_1')];

      await _pumpPlan(tester, _FakeBilling(_me(subs: subs, portal: true)));
      expect(find.text('Manage billing'), findsOneWidget);

      await _pumpPlan(tester, _FakeBilling(_me(subs: subs, portal: false)));
      expect(find.text('Manage billing'), findsNothing);
    });

    testWidgets('manage_billing_never_on_mobile_even_with_portal_available',
        (tester) async {
      for (final store in [kAppStore, kPlay]) {
        _as(_store(store));
        await _pumpPlan(
            tester,
            _FakeBilling(_me(
              subs: [_sub('stripe', 'tier_1')],
              channels: ['stripe', 'app_store', 'play'],
              portal: true,
            )));
        expect(find.text('Manage billing'), findsNothing, reason: store);
      }
    });
  });

  group('held and own-store subscriptions (I1-2, I1-3, I1-4)', () {
    testWidgets('withdrawal_button_only_on_web', (tester) async {
      _as(null);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
              subs: [_sub('stripe', 'tier_1')], withdrawalOpen: true)));
      expect(find.text('Withdraw and get a refund'), findsOneWidget);

      for (final (store, channel) in [(kAppStore, 'app_store'), (kPlay, 'play')]) {
        _as(_store(store));
        await _pumpPlan(
            tester,
            _FakeBilling(_me(
              subs: [_sub(store, 'tier_1')],
              channels: [channel],
              withdrawalOpen: true,
            )));
        expect(find.text('Withdraw and get a refund'), findsNothing,
            reason: store);
      }
    });

    testWidgets('unpaid_own_store_subscription_shows_manage_and_no_purchase',
        (tester) async {
      final store = _store(kPlay);
      _as(store);
      final opened = <String>[];
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_1', status: 'unpaid')],
            channels: ['play'],
          )),
          opened: opened);

      expect(find.text('Your payment needs attention in Google Play'),
          findsOneWidget);
      expect(find.textContaining('Choose'), findsNothing);
      await tester.tap(find.text('Manage subscription'));
      await tester.pumpAndSettle();
      expect(opened.single,
          startsWith('https://play.google.com/store/account/subscriptions'));
      expect(store.buys, isEmpty);
    });

    testWidgets('paused_play_subscription_shows_manage_and_no_purchase',
        (tester) async {
      final store = _store(kPlay);
      _as(store);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_1', status: 'paused')],
            channels: ['play'],
          )));

      expect(find.text('Your subscription is paused in Google Play'),
          findsOneWidget);
      expect(find.text('Manage subscription'), findsOneWidget);
      expect(find.textContaining('Choose'), findsNothing);
      expect(store.buys, isEmpty);
    });

    testWidgets('tiles_follow_own_store_subscription_under_admin_comp',
        (tester) async {
      final store = _store(kPlay);
      _as(store);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_1')],
            channels: ['play'],
            plan: 'tier_2',
          )));

      expect(find.text('Choose Tier 1'), findsNothing);
      await tester.tap(find.text('Choose Tier 2'));
      await tester.pumpAndSettle();
      expect(store.buys.single.fromProductId, 'traxjourney.tier_1');
      expect(store.buys.single.change, TierChange.upgrade);
    });

    testWidgets('play_direction_uses_own_subscription_plan', (tester) async {
      final store = _store(kPlay);
      _as(store);
      await _pumpPlan(
          tester,
          _FakeBilling(_me(
            subs: [_sub(kPlay, 'tier_2')],
            channels: ['play'],
            plan: 'tier_1',
          )));

      await tester.tap(find.text('Choose Tier 1'));
      await tester.pumpAndSettle();
      expect(store.buys.single.change, TierChange.downgrade);
    });

    testWidgets('held_tier_is_not_labelled_current_plan', (tester) async {
      for (final held in ['paused', 'unpaid']) {
        final store = _store(kPlay);
        _as(store);
        await _pumpPlan(
            tester,
            _FakeBilling(_me(
              subs: [_sub(kPlay, 'tier_2', status: held)],
              channels: ['play'],
              plan: 'free',
            )));

        // Only the Free tile is current; the held tier is not, and cannot be
        // bought.
        expect(find.text('Current plan'), findsOneWidget, reason: held);
        final tiles = tester.widgetList<PlanTile>(find.byType(PlanTile));
        expect([for (final t in tiles) if (t.isCurrent) t.plan.id], ['free'],
            reason: held);
        expect(find.textContaining('Choose'), findsNothing, reason: held);
        expect(store.buys, isEmpty);
      }
    });
  });
}
