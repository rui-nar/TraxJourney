/// Billing: plan, usage, and the quota errors the server sends back (#121).
///
/// Everything here is plain Dart over [ApiClient] — no widgets — so the parsing
/// rules (which are where the bugs live) are unit-testable with a MockClient.
///
/// A self-hosted instance reports `billing_enabled: false`, and the UI hides
/// every billing affordance rather than showing a plan nobody can buy.
library;

import 'dart:convert';

import '../api/client.dart';

/// Route of the plan page. Shared with the router and used as the return path
/// the payment provider sends the browser back to, so the two cannot drift.
const String kPlanRoute = '/settings/plan';

class PlanLimits {
  /// null = unlimited.
  final int? maxProjects;
  final int? maxStorageBytes;

  /// Calendar length of one trip, first day to last inclusive — empty days in
  /// the middle count.
  final int? maxTripDays;

  /// Videos a month, and the tallest a video may be. null = unlimited, or
  /// from a server that predates them.
  final int? maxVideosPerMonth;
  final int? maxVideoHeight;

  const PlanLimits({
    this.maxProjects,
    this.maxStorageBytes,
    this.maxTripDays,
    this.maxVideosPerMonth,
    this.maxVideoHeight,
  });

  factory PlanLimits.fromJson(Map<String, dynamic>? json) => PlanLimits(
        maxProjects: (json?['max_projects'] as num?)?.toInt(),
        maxStorageBytes: (json?['max_storage_bytes'] as num?)?.toInt(),
        maxTripDays: (json?['max_trip_days'] as num?)?.toInt(),
        maxVideosPerMonth: (json?['max_videos_per_month'] as num?)?.toInt(),
        maxVideoHeight: (json?['max_video_height'] as num?)?.toInt(),
      );

  /// Does this plan cover [needed] of [resource]? An unlimited plan always does.
  bool covers(String resource, int needed) {
    final limit = switch (resource) {
      'projects' => maxProjects,
      'storage' => maxStorageBytes,
      'trip_days' => maxTripDays,
      'videos' => maxVideosPerMonth,
      'video_height' => maxVideoHeight,
      _ => null,
    };
    return limit == null || needed <= limit;
  }
}

/// A trial that is running: the plan it grants and when it ends (#718).
class TrialInfo {
  final String plan;
  final String planName;

  /// Unix seconds.
  final double endsAt;

  const TrialInfo({required this.plan, this.planName = '', required this.endsAt});

  static TrialInfo? fromJson(Object? json) {
    if (json is! Map) return null;
    final plan = json['plan'] as String? ?? '';
    if (plan.isEmpty) return null;
    return TrialInfo(
      plan: plan,
      planName: json['plan_name'] as String? ?? '',
      endsAt: (json['ends_at'] as num?)?.toDouble() ?? 0,
    );
  }

  /// The name to show: the server's, else the id.
  String get label => planName.isEmpty ? plan : planName;
}

class BillingStatus {
  final bool billingEnabled;
  final bool quotasEnforced;
  final String plan;
  final String planName;
  final String status;
  final bool cancelAtPeriodEnd;
  final double currentPeriodEnd;
  final bool adminOverride;

  /// Tier this subscription switches to when the paid period ends, or ''.
  ///
  /// A downgrade is agreed now and applied later, so between the two there is a
  /// plan the account is *moving to* that [plan] must not name.
  final String pendingPlan;
  final String pendingPlanName;

  /// When [pendingPlan] takes effect; unix seconds, 0 when nothing is pending.
  final double pendingPlanAt;

  /// True while withdrawing refunds the unused part of the current period —
  /// until the end of the 14th day after the subscription started (issue
  /// #441). The server decides;
  /// the client only uses it to show the "Withdraw" action.
  final bool withdrawalOpen;

  /// When the withdrawal window closes; unix seconds, 0 when unknown.
  final double withdrawalClosesAt;

  final PlanLimits limits;
  final int projects;
  final int storageBytes;

  /// Store that sold the plan in force: `stripe`, `app_store`, `play`, or ''
  /// when nothing grants one (#581). Every field above describes that
  /// subscription.
  final String store;

  /// Every subscription that is live or still grants a plan, in any store.
  final List<StoreSubscriptionInfo> subscriptions;

  /// Two subscriptions will renew: the user pays twice, and the app says so.
  final bool duplicate;

  /// Stores this server can verify a purchase from right now, a subset of
  /// `stripe`, `app_store` and `play`. An older server, which knew Stripe
  /// alone, omits it: it then reads as `stripe` when billing is on.
  final List<String> purchaseChannels;

  /// Ties an app-store purchase to this account: passed to the store as
  /// `applicationUserName`, which becomes `appAccountToken` on iOS and
  /// `obfuscatedAccountId` on Play. '' when billing is off.
  final String storeAccountToken;

  /// The Stripe billing portal has something to show: a customer and at least
  /// one Stripe subscription, live or ended. An older server omits it, and the
  /// rule it kept, [canManage], stands in.
  final bool portalAvailable;

  /// The trial while it runs, else null (#718).
  final TrialInfo? trial;

  /// The plan in force comes from the trial, not from a subscription or an
  /// admin's grant.
  final bool trialGrantsPlan;

  /// When a trial that is over ended, unix seconds; 0 when none.
  final double trialEndedAt;

  /// Adding data is paused: the account holds more than its plan covers.
  final bool overPlan;

  /// Why, among `projects`, `storage` and `trip_days`.
  final List<String> overPlanReasons;

  /// The plan a live subscription grants, `free` when none does. During a
  /// trial it can be weaker than [plan]. An older server omits it: it then
  /// reads as [plan], which is what it meant before trials existed.
  final String subscribedPlan;

  /// This account may turn the TraxJourney mark off exports (BRAND_MARK_PLAN
  /// D2). Null when the server doesn't say (an older one): the choice is then
  /// not offered.
  final bool? brandMarkRemovable;

  const BillingStatus({
    required this.billingEnabled,
    required this.quotasEnforced,
    required this.plan,
    required this.planName,
    required this.status,
    required this.cancelAtPeriodEnd,
    required this.currentPeriodEnd,
    required this.adminOverride,
    this.pendingPlan = '',
    this.pendingPlanName = '',
    this.pendingPlanAt = 0,
    this.withdrawalOpen = false,
    this.withdrawalClosesAt = 0,
    required this.limits,
    required this.projects,
    required this.storageBytes,
    this.store = '',
    this.subscriptions = const [],
    this.duplicate = false,
    this.purchaseChannels = const [],
    this.storeAccountToken = '',
    this.portalAvailable = false,
    this.trial,
    this.trialGrantsPlan = false,
    this.trialEndedAt = 0,
    this.overPlan = false,
    this.overPlanReasons = const [],
    String? subscribedPlan,
    this.brandMarkRemovable,
  }) : subscribedPlan = subscribedPlan ?? plan;

  factory BillingStatus.fromJson(Map<String, dynamic> json) {
    final usage = (json['usage'] as Map?)?.cast<String, dynamic>() ?? const {};
    final billingEnabled = json['billing_enabled'] == true;
    final status = json['status'] as String? ?? 'none';
    final channels = json['purchase_channels'] as List?;
    return BillingStatus(
      billingEnabled: billingEnabled,
      quotasEnforced: json['quotas_enforced'] == true,
      plan: json['plan'] as String? ?? 'free',
      planName: json['plan_name'] as String? ?? 'Free',
      status: status,
      cancelAtPeriodEnd: json['cancel_at_period_end'] == true,
      currentPeriodEnd: (json['current_period_end'] as num?)?.toDouble() ?? 0,
      adminOverride: json['admin_override'] == true,
      pendingPlan: json['pending_plan'] as String? ?? '',
      pendingPlanName: json['pending_plan_name'] as String? ?? '',
      pendingPlanAt: (json['pending_plan_at'] as num?)?.toDouble() ?? 0,
      withdrawalOpen: json['withdrawal_open'] == true,
      withdrawalClosesAt:
          (json['withdrawal_closes_at'] as num?)?.toDouble() ?? 0,
      limits: PlanLimits.fromJson((json['limits'] as Map?)?.cast<String, dynamic>()),
      projects: (usage['projects'] as num?)?.toInt() ?? 0,
      storageBytes: (usage['storage_bytes'] as num?)?.toInt() ?? 0,
      store: json['store'] as String? ?? '',
      subscriptions: (json['subscriptions'] as List?)
              ?.map((e) => StoreSubscriptionInfo.fromJson(
                  (e as Map).cast<String, dynamic>()))
              .toList() ??
          const [],
      duplicate: json['duplicate'] == true,
      purchaseChannels: channels != null
          ? channels.map((e) => e.toString()).toList()
          : billingEnabled
              ? const ['stripe']
              : const [],
      storeAccountToken: json['store_account_token'] as String? ?? '',
      portalAvailable: json.containsKey('portal_available')
          ? json['portal_available'] == true
          : status != 'none',
      trial: TrialInfo.fromJson(json['trial']),
      trialGrantsPlan: json['trial_grants_plan'] == true,
      trialEndedAt: (json['trial_ended_at'] as num?)?.toDouble() ?? 0,
      overPlan: json['over_plan'] == true,
      overPlanReasons: (json['over_plan_reasons'] as List?)
              ?.map((e) => e.toString())
              .toList() ??
          const [],
      subscribedPlan: json['subscribed_plan'] as String?,
      brandMarkRemovable: json['brand_mark_removable'] as bool?,
    );
  }

  /// The account pays for a plan. A plan that only the trial grants is not
  /// paid for: nothing is charged and nothing renews (#718).
  bool get isPaid => plan != 'free' && !(trialGrantsPlan && status == 'none');

  /// The plan the plan page treats as the current subscription when offering
  /// purchases. Only while a trial grants the plan is it [subscribedPlan]
  /// (empty when the account pays for nothing: no card is current). In every
  /// other case it stays [plan]: an admin-granted plan is still marked current
  /// and not offered for sale, and a server that sends no trial changes
  /// nothing.
  String get currentForPurchase =>
      trialGrantsPlan ? (subscribedPlan == 'free' ? '' : subscribedPlan) : plan;

  /// True once the user has a provider account, i.e. the portal can be opened.
  bool get canManage => status != 'none';

  /// True while a subscription is actually running, so it can be *moved* to
  /// another tier rather than bought.
  ///
  /// Deliberately not the same as [isPaid]: a cancelled subscription still
  /// grants its plan until the period ends, but nothing will renew it, so
  /// changing tier means buying again. Mirrors `subscription_is_live` on the
  /// server, which stays the authority — the client only uses this to choose
  /// which button to show.
  bool get isLive =>
      status == 'active' || status == 'trialing' || status == 'past_due';

  /// True while the provider could still charge for this subscription, so
  /// deleting the account cancels it (issue #429).
  ///
  /// Wider than [isLive]: an `unpaid`, `incomplete` or `paused` subscription
  /// grants nothing but can still take money. Mirrors
  /// `_ENDED_SUBSCRIPTION_STATUSES` in `src/auth/account_deletion.py`, which
  /// decides what the server actually cancels.
  bool get mayStillBill =>
      !const {'', 'none', 'canceled', 'incomplete_expired'}.contains(status);

  /// Fraction of the storage allowance in use, or null when unlimited.
  double? get storageFraction {
    final limit = limits.maxStorageBytes;
    if (limit == null || limit <= 0) return null;
    return (storageBytes / limit).clamp(0.0, 1.0);
  }
}

/// One subscription of the account, in any store (#581): an entry of `/me`'s
/// `subscriptions`.
class StoreSubscriptionInfo {
  /// `stripe`, `app_store` or `play`.
  final String store;
  final String plan;
  final String planName;
  final String status;

  /// Unix seconds, 0 when unknown.
  final double currentPeriodEnd;
  final bool cancelAtPeriodEnd;
  final String pendingPlan;

  /// Unix seconds, 0 when nothing is pending.
  final double pendingPlanAt;

  /// Stripe price lookup key, or the store's product id.
  final String productId;

  const StoreSubscriptionInfo({
    required this.store,
    required this.plan,
    this.planName = '',
    required this.status,
    this.currentPeriodEnd = 0,
    this.cancelAtPeriodEnd = false,
    this.pendingPlan = '',
    this.pendingPlanAt = 0,
    this.productId = '',
  });

  factory StoreSubscriptionInfo.fromJson(Map<String, dynamic> json) =>
      StoreSubscriptionInfo(
        store: json['store'] as String? ?? '',
        plan: json['plan'] as String? ?? 'free',
        planName: json['plan_name'] as String? ?? '',
        status: json['status'] as String? ?? 'none',
        currentPeriodEnd:
            (json['current_period_end'] as num?)?.toDouble() ?? 0,
        cancelAtPeriodEnd: json['cancel_at_period_end'] == true,
        pendingPlan: json['pending_plan'] as String? ?? '',
        pendingPlanAt: (json['pending_plan_at'] as num?)?.toDouble() ?? 0,
        productId: json['product_id'] as String? ?? '',
      );
}

class PlanInfo {
  final String id;
  final String name;
  final String priceLabel;
  final List<String> features;
  final PlanLimits limits;

  /// This deployment sells this plan right now. A self-hosted server still
  /// lists the default catalogue, prices included, so a price is only worth
  /// quoting from a purchasable plan (#432). An older server omits the field,
  /// which reads as false: better no price than a wrong one.
  final bool purchasable;

  /// This plan's product id in each app store, by store (`app_store`,
  /// `play`). Empty for Free, and from a server that predates in-app purchase.
  final Map<String, String> storeProducts;

  const PlanInfo({
    required this.id,
    required this.name,
    required this.priceLabel,
    required this.features,
    this.limits = const PlanLimits(),
    this.purchasable = false,
    this.storeProducts = const {},
  });

  factory PlanInfo.fromJson(Map<String, dynamic> json) => PlanInfo(
        id: json['id'] as String? ?? '',
        name: json['name'] as String? ?? '',
        priceLabel: json['price_label'] as String? ?? '',
        features:
            (json['features'] as List?)?.map((e) => e.toString()).toList() ?? const [],
        limits: PlanLimits.fromJson(
            (json['limits'] as Map?)?.cast<String, dynamic>()),
        purchasable: json['purchasable'] == true,
        storeProducts: (json['store_products'] as Map?)?.map(
                (k, v) => MapEntry(k.toString(), v.toString())) ??
            const {},
      );

  bool get isFree => id == 'free';
}

/// A 402 from the server: the action is allowed in principle, on a bigger plan.
class QuotaError {
  /// "projects" | "storage" | "trip_days" | "videos" | "video_height"
  final String resource;
  final String plan;
  final String detail;
  final int? limit;
  final int used;

  /// What the refused action would have needed — the number a plan has to cover
  /// for the upgrade to actually solve the problem.
  final int needed;

  /// The refused account has a live subscription, in any store. Null when the
  /// server did not say (an older server, or a refusal that is not about a
  /// plan, like `video_height`): the caller then falls back to `plan != free`.
  final bool? subscribed;

  /// The account whose limit was measured: the trip owner's for trip data, the
  /// caller's for a new trip or a video. Null when the server did not say (an
  /// older one), which reads as the caller's own.
  final int? accountId;

  const QuotaError({
    required this.resource,
    required this.plan,
    required this.detail,
    required this.limit,
    required this.used,
    this.needed = 0,
    this.subscribed,
    this.accountId,
  });

  /// Parse a quota object: a 402 body, or the `quota` of a photo-fetch summary.
  factory QuotaError.fromJson(Map body) => QuotaError(
        resource: body['resource'] as String? ?? '',
        plan: body['plan'] as String? ?? '',
        detail: body['detail'] as String? ?? 'Your plan is full.',
        limit: (body['limit'] as num?)?.toInt(),
        used: (body['used'] as num?)?.toInt() ?? 0,
        needed: (body['needed'] as num?)?.toInt() ??
            (body['used'] as num?)?.toInt() ?? 0,
        subscribed: body['subscribed'] as bool?,
        accountId: (body['account_id'] as num?)?.toInt(),
      );

  /// The refusal is about the signed-in account [myId], so buying a plan can
  /// lift it. An absent [accountId] means the caller's own.
  bool isOwnAccount(int? myId) => accountId == null || accountId == myId;

  /// Parse a 402 quota response, or null if [e] is any other failure.
  ///
  /// Returning null rather than throwing keeps the caller's existing error
  /// handling intact — only a genuine quota refusal opens the upgrade prompt.
  static QuotaError? fromApiException(ApiException e) {
    if (e.statusCode != 402) return null;
    try {
      final body = jsonDecode(e.body);
      if (body is! Map || body['code'] != 'quota_exceeded') return null;
      return QuotaError.fromJson(body);
    } catch (_) {
      return null;
    }
  }
}

class BillingService {
  final ApiClient _api;

  BillingService([ApiClient? client]) : _api = client ?? api;

  Future<BillingStatus> status() async {
    final data = await _api.get('/api/billing/me') as Map<String, dynamic>;
    return BillingStatus.fromJson(data);
  }

  Future<List<PlanInfo>> plans() async {
    final data = await _api.get('/api/billing/plans') as List;
    return data
        .map((e) => PlanInfo.fromJson((e as Map).cast<String, dynamic>()))
        .toList();
  }

  /// URL of the provider-hosted checkout page for [plan].
  Future<String> checkoutUrl({
    String? plan,
    String returnPath = kPlanRoute,
  }) async {
    final data = await _api.post('/api/billing/checkout', {
      'plan': ?plan,
      'return_path': returnPath,
    }) as Map<String, dynamic>;
    return data['url'] as String? ?? '';
  }

  /// URL of the provider-hosted flow that moves a *live* subscription to [plan].
  ///
  /// Distinct from [checkoutUrl] because the provider's checkout always creates
  /// a new subscription — a subscriber sent there pays twice. Throws
  /// [NotSubscribed] when there is nothing running to change, which is the
  /// caller's cue to buy through [checkoutUrl] instead.
  Future<String> planChangeUrl({
    required String plan,
    String returnPath = kPlanRoute,
  }) async {
    try {
      final data = await _api.post('/api/billing/change-plan', {
        'plan': plan,
        'return_path': returnPath,
      }) as Map<String, dynamic>;
      return data['url'] as String? ?? '';
    } on ApiException catch (e) {
      if (NotSubscribed.matches(e)) throw const NotSubscribed();
      rethrow;
    }
  }

  /// URL that takes the user to [plan], whichever provider flow that means.
  ///
  /// The whole change-versus-buy decision, in one place: a subscriber's
  /// subscription is *moved*, everyone else *buys* one. A `not_subscribed`
  /// refusal falls back to checkout rather than surfacing — the subscription
  /// can end between rendering a plan list and tapping it, and the server is
  /// the authority on which flow applies.
  Future<String> urlToReach({
    required String plan,
    required bool subscribed,
    String returnPath = kPlanRoute,
  }) async {
    if (subscribed) {
      try {
        return await planChangeUrl(plan: plan, returnPath: returnPath);
      } on NotSubscribed {
        // fall through and buy one
      }
    }
    return checkoutUrl(plan: plan, returnPath: returnPath);
  }

  /// URL of the provider-hosted billing portal (change card, cancel, invoices).
  Future<String> portalUrl({String returnPath = kPlanRoute}) async {
    final data = await _api.post('/api/billing/portal', {
      'return_path': returnPath,
    }) as Map<String, dynamic>;
    return data['url'] as String? ?? '';
  }

  /// What withdrawing now would do, estimated from the provider's invoice
  /// the way the refund itself is computed (issue #441): what would go back
  /// to the card, and what would be owed and refunded by hand. Changes
  /// nothing.
  Future<Withdrawal> withdrawalQuote() async {
    final data = await _api.get('/api/billing/withdraw') as Map<String, dynamic>;
    return Withdrawal(
      refunded: Money.fromJson(data, 'amount_cents'),
      owed: Money.fromJson(data, 'owed_cents'),
    );
  }

  /// Withdraw: cancel the subscription now and refund the unused part.
  /// Safe to repeat — the server never refunds a subscription twice.
  Future<Withdrawal> withdraw() async {
    final data =
        await _api.post('/api/billing/withdraw', const {}) as Map<String, dynamic>;
    return Withdrawal(
      refunded: Money.fromJson(data, 'refunded_cents'),
      owed: Money.fromJson(data, 'owed_cents'),
    );
  }
}

/// The app-store verify routes (#581).
///
/// An extension rather than members: the screens' tests stand in for
/// [BillingService] with fakes that implement it, and none of them buys from a
/// store — purchases reach the server through `PurchaseSync`, which uses the
/// real service. Same library, so it reaches `_api` like the members do.
extension StoreVerification on BillingService {
  /// Sends a StoreKit 2 transaction (its JWS) for the server to verify and
  /// record, and returns the account's billing state with it applied (#581).
  Future<BillingStatus> verifyAppStore(String signedTransaction) async {
    final data = await _api.post('/api/billing/app-store/transactions', {
      'signed_transaction': signedTransaction,
    }) as Map<String, dynamic>;
    return BillingStatus.fromJson(data);
  }

  /// Sends a Google Play purchase for the server to fetch from Play,
  /// acknowledge and record, and returns the account's billing state with it
  /// applied (#581).
  Future<BillingStatus> verifyPlay(String productId, String purchaseToken) async {
    final data = await _api.post('/api/billing/play/purchases', {
      'product_id': productId,
      'purchase_token': purchaseToken,
    }) as Map<String, dynamic>;
    return BillingStatus.fromJson(data);
  }
}

/// What a withdrawal did (issue #441).
class Withdrawal {
  final Money refunded;

  /// Owed but not refundable automatically: the server recorded it, and it is
  /// refunded by hand. Zero almost always.
  final Money owed;

  const Withdrawal({required this.refunded, required this.owed});
}

/// An amount in the smallest currency unit, as the server sends it.
class Money {
  final int cents;

  /// ISO code, lower case, as the payment provider reports it ("eur").
  final String currency;

  const Money(this.cents, this.currency);

  factory Money.fromJson(Map<String, dynamic> json, String field) => Money(
        (json[field] as num?)?.toInt() ?? 0,
        json['currency'] as String? ?? '',
      );

  /// "€2.66" — euro, the one currency sold, the way the plan prices read.
  /// Anything else falls back to "2.66 USD".
  String get label {
    final amount = (cents / 100).toStringAsFixed(2);
    if (currency.toLowerCase() == 'eur' || currency.isEmpty) return '€$amount';
    return '$amount ${currency.toUpperCase()}';
  }
}

/// The server has no running subscription to move — buy one instead.
///
/// Not an error to show anyone: it is the ordinary answer for someone on the
/// free plan, or whose subscription is cancelled but still inside its paid
/// period, and the caller silently falls back to checkout.
class NotSubscribed implements Exception {
  const NotSubscribed();

  /// True when [e] is the server's 409 `not_subscribed`, not some other 409.
  static bool matches(ApiException e) {
    if (e.statusCode != 409) return false;
    try {
      final body = jsonDecode(e.body);
      return body is Map && body['code'] == 'not_subscribed';
    } catch (_) {
      return false;
    }
  }
}

/// "1.4 GB" / "512 MB" / "18 KB" — sizes as a person would write them.
String formatBytes(int bytes) {
  if (bytes < 1024) return '$bytes B';
  const units = ['KB', 'MB', 'GB', 'TB'];
  var value = bytes / 1024;
  var unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  final rounded = value >= 10 ? value.toStringAsFixed(0) : value.toStringAsFixed(1);
  return '$rounded ${units[unit]}';
}
