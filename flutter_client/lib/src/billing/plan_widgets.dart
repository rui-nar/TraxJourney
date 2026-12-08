/// The two pieces of billing UI that appear in more than one place (#153).
///
/// [PlanTile] renders one tier; [PlanUsage] renders one "used / allowed" bar.
/// Both are shared between the Settings summary card, the plan page and the
/// upgrade sheet — the same numbers described three different ways is exactly
/// how a limit shown to a user starts disagreeing with the limit enforced on
/// them.
library;

import 'package:flutter/foundation.dart' show ValueListenable;
import 'package:material_ui/material_ui.dart';

import '../core/brand.dart' show kAppPackageId;
import '../core/legal_links.dart';
import 'billing_service.dart';
import 'purchase_sync.dart';
import 'store_purchases.dart';

/// One tier: name, price, what it includes, and the action that reaches it.
class PlanTile extends StatelessWidget {
  final PlanInfo plan;
  final bool isCurrent;
  final bool isRecommended;
  final bool busy;

  /// Button label, or null when this tile offers nothing to do.
  final String? action;
  final VoidCallback onChoose;

  /// What to show as the price instead of [PlanInfo.priceLabel]: a store sells
  /// at its own, localized price, never ours (D13). '' shows no price.
  final String? priceText;

  const PlanTile({
    super.key,
    required this.plan,
    required this.isCurrent,
    required this.isRecommended,
    required this.busy,
    required this.action,
    required this.onChoose,
    this.priceText,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final price = priceText ?? plan.priceLabel;
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        border: Border.all(
          color: isRecommended ? theme.colorScheme.primary : theme.dividerColor,
          width: isRecommended ? 1.5 : 1,
        ),
        borderRadius: BorderRadius.circular(12),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              // Name and price wrap onto a second line rather than pushing the
              // badge off the edge — the three together overflow a 360 px phone
              // once the tier names get any longer (issue #153).
              Expanded(
                child: Wrap(
                  spacing: 8,
                  crossAxisAlignment: WrapCrossAlignment.center,
                  children: [
                    Text(plan.name, style: theme.textTheme.titleMedium),
                    if (price.isNotEmpty)
                      Text(price, style: theme.textTheme.bodySmall),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              if (isCurrent)
                Text('Current plan', style: theme.textTheme.labelSmall)
              else if (isRecommended)
                Text('Recommended',
                    style: theme.textTheme.labelSmall
                        ?.copyWith(color: theme.colorScheme.primary)),
            ],
          ),
          const SizedBox(height: 10),
          for (final feature in plan.features)
            Padding(
              padding: const EdgeInsets.only(bottom: 4),
              child: Row(
                children: [
                  Icon(Icons.check_rounded,
                      size: 16, color: theme.colorScheme.primary),
                  const SizedBox(width: 6),
                  Expanded(
                      child: Text(feature, style: theme.textTheme.bodySmall)),
                ],
              ),
            ),
          if (action != null) ...[
            const SizedBox(height: 12),
            SizedBox(
              width: double.infinity,
              child: ElevatedButton(
                onPressed: busy ? null : onChoose,
                child: busy
                    ? const SizedBox(
                        width: 16, height: 16,
                        child: CircularProgressIndicator(strokeWidth: 2))
                    : Text(action!),
              ),
            ),
          ],
        ],
      ),
    );
  }
}

/// One "used / allowed" row with its bar. [fraction] null = unlimited.
class PlanUsage extends StatelessWidget {
  final String label;
  final String used;
  final String limit;
  final double? fraction;

  const PlanUsage({
    super.key,
    required this.label,
    required this.used,
    required this.limit,
    required this.fraction,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        _LabelledValue(label: label, value: '$used / $limit'),
        const SizedBox(height: 6),
        ClipRRect(
          borderRadius: BorderRadius.circular(4),
          child: LinearProgressIndicator(
            value: fraction ?? 0,
            minHeight: 6,
            backgroundColor: theme.colorScheme.surfaceContainerHighest,
          ),
        ),
      ],
    );
  }
}

/// The three usage bars for [status], in the order the limits are enforced.
///
/// Built from [BillingStatus] rather than from loose numbers so the summary
/// card and the plan page cannot show different things.
class PlanUsageBars extends StatelessWidget {
  final BillingStatus status;

  const PlanUsageBars({super.key, required this.status});

  @override
  Widget build(BuildContext context) {
    final maxProjects = status.limits.maxProjects;
    final maxStorage = status.limits.maxStorageBytes;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        PlanUsage(
          label: 'Trips',
          used: '${status.projects}',
          limit: maxProjects == null ? 'unlimited' : '$maxProjects',
          fraction: maxProjects == null
              ? null
              : (status.projects / maxProjects).clamp(0.0, 1.0),
        ),
        const SizedBox(height: 12),
        PlanUsage(
          label: 'Photos',
          used: formatBytes(status.storageBytes),
          limit: maxStorage == null ? 'unlimited' : formatBytes(maxStorage),
          fraction: status.storageFraction,
        ),
        const SizedBox(height: 12),
        // No bar: nothing is "used up" here — it is a ceiling on one trip, not
        // a running total across the account.
        _LabelledValue(
          label: 'Trip length',
          value: status.limits.maxTripDays == null
              ? 'any length'
              : 'up to ${status.limits.maxTripDays} days',
        ),
      ],
    );
  }
}

/// A label on the left, its value on the right, on one line where they fit.
///
/// The label yields rather than the row overflowing: these sit inside a card
/// inside a page, so the width they get is already three levels of padding
/// short of the screen, and "500 MB / 500 MB" against a long label does not fit
/// a narrow phone.
class _LabelledValue extends StatelessWidget {
  final String label;
  final String value;

  const _LabelledValue({required this.label, required this.value});

  @override
  Widget build(BuildContext context) {
    final style = Theme.of(context).textTheme.bodySmall;
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Expanded(child: Text(label, style: style)),
        const SizedBox(width: 8),
        Text(value, style: style, textAlign: TextAlign.end),
      ],
    );
  }
}

/// "Switching to Tier 1 on 3 September", or null when nothing is scheduled.
///
/// Pure and exported so the wording is testable without a widget. A downgrade
/// is agreed now and applied when the paid period ends, and between the two the
/// account still reports the old tier — without this the page looks exactly as
/// it did before the request (issue #153).
String? pendingPlanNotice(BillingStatus status) {
  if (status.pendingPlan.isEmpty) return null;
  final name =
      status.pendingPlanName.isEmpty ? status.pendingPlan : status.pendingPlanName;
  if (status.pendingPlanAt <= 0) return 'Switching to $name.';
  final when = DateTime.fromMillisecondsSinceEpoch(
      (status.pendingPlanAt * 1000).round(),
      isUtc: true).toLocal();
  return 'Switching to $name on ${_dayAndMonth(when)}.';
}

/// What the plan page says above "Withdraw and get a refund" (issue #441).
///
/// The window runs to the end of a UTC calendar day, and the server sends the
/// first instant after it; the day named is the one before that, in UTC — a
/// local date could name the next day east of Greenwich.
String withdrawalNotice(BillingStatus status) {
  const rest = 'you can withdraw: your plan ends now and the unused part of '
      'the period you paid for is refunded.';
  if (status.withdrawalClosesAt <= 0) {
    return 'Within 14 days of starting this subscription, $rest';
  }
  final lastDay = DateTime.fromMillisecondsSinceEpoch(
      (status.withdrawalClosesAt * 1000).round() - 1,
      isUtc: true);
  return 'Until the end of ${_dayAndMonth(lastDay)} (UTC), $rest';
}

const _months = [
  'January', 'February', 'March', 'April', 'May', 'June',
  'July', 'August', 'September', 'October', 'November', 'December',
];

String _dayAndMonth(DateTime d) => '${d.day} ${_months[d.month - 1]}';

/// "21 December" for a unix-seconds instant, in the local calendar, as the
/// pending-plan notice words its date.
String dayAndMonthOf(double unixSeconds) => _dayAndMonth(
    DateTime.fromMillisecondsSinceEpoch((unixSeconds * 1000).round(),
            isUtc: true)
        .toLocal());

/// "Ends soon" / "Payment failed" / "Granted" — the one thing about a
/// subscription that is not obvious from its plan name.
class PlanStatusChip extends StatelessWidget {
  final BillingStatus status;

  const PlanStatusChip({super.key, required this.status});

  /// The label for [status], or null when there is nothing worth saying.
  ///
  /// A scheduled change outranks "Ends soon": both are cancellations at the
  /// provider, but "switching to Tier 1" is the true and less alarming one.
  static String? labelFor(BillingStatus status) {
    if (status.adminOverride) return 'Granted';
    if (status.pendingPlan.isNotEmpty) return 'Plan changing';
    if (status.cancelAtPeriodEnd) return 'Ends soon';
    if (status.status == 'past_due') return 'Payment failed';
    return null;
  }

  @override
  Widget build(BuildContext context) {
    final label = labelFor(status);
    if (label == null) return const SizedBox.shrink();
    final theme = Theme.of(context);
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      decoration: BoxDecoration(
        color: theme.colorScheme.secondaryContainer,
        borderRadius: BorderRadius.circular(999),
      ),
      child: Text(label,
          style: theme.textTheme.labelSmall
              ?.copyWith(color: theme.colorScheme.onSecondaryContainer)),
    );
  }
}

// ── Which store sells, and who manages what (#581, D8, D9, D13) ─────────────

/// Where the app runs, as far as buying a plan is concerned. Desktop sells the
/// way the web does: through Stripe, in the browser.
enum PlanPlatform {
  web,
  ios,
  android;

  /// The current platform, as the app's purchase sync says: it exists on iOS
  /// and Android only (`startPurchaseSync`), and names the store of each. Tests
  /// choose theirs by swapping [purchaseSync].
  static PlanPlatform get current => switch (purchaseSync?.store.store) {
        kAppStore => PlanPlatform.ios,
        kPlay => PlanPlatform.android,
        _ => PlanPlatform.web,
      };

  bool get isMobile => this != PlanPlatform.web;

  /// The seller whose plans this platform manages, as `/me` spells it.
  String get store => switch (this) {
        PlanPlatform.web => kStripe,
        PlanPlatform.ios => kAppStore,
        PlanPlatform.android => kPlay,
      };
}

const String kStripe = 'stripe';

/// App Store's page of the subscriptions of the signed-in Apple ID (D9).
const String kAppStoreSubscriptionsUrl =
    'https://apps.apple.com/account/subscriptions';

/// How a plan is bought on a platform.
enum PlanChannel {
  /// Stripe checkout in the browser: the web, as ever.
  stripe,

  /// The device's own store.
  store,

  /// This server does not sell through this device's store: nothing to buy.
  unavailable,
}

/// The channel for [platform], given what the server says it can verify. A
/// phone never gets Stripe, whatever [status] says (D9); [status] null is a
/// `/me` that did not load.
PlanChannel planChannel(PlanPlatform platform, BillingStatus? status) {
  if (platform == PlanPlatform.web) return PlanChannel.stripe;
  if (status == null) return PlanChannel.unavailable;
  return status.purchaseChannels.contains(platform.store)
      ? PlanChannel.store
      : PlanChannel.unavailable;
}

bool _isLiveStatus(String status) =>
    status == 'active' || status == 'trialing' || status == 'past_due';

/// Subscriptions that are running, in any store.
List<StoreSubscriptionInfo> liveSubscriptions(BillingStatus status) =>
    status.subscriptions.where((s) => _isLiveStatus(s.status)).toList();

bool _isInForce(String status) =>
    _isLiveStatus(status) || status == 'unpaid' || status == 'paused';

/// This device's store's own subscription that is in force: running, or
/// unpaid / paused (granting nothing but still held there). A running one wins.
/// Null on the web and when the store sold none.
StoreSubscriptionInfo? ownInForceSubscription(
    PlanPlatform platform, BillingStatus? status) {
  if (status == null || !platform.isMobile) return null;
  final own = status.subscriptions
      .where((s) => s.store == platform.store && _isInForce(s.status));
  return own.where((s) => _isLiveStatus(s.status)).firstOrNull ??
      own.firstOrNull;
}

/// The own-store subscription that is in force but not running (unpaid or
/// paused): fixed in the store, and no purchase or change is offered meanwhile.
StoreSubscriptionInfo? ownHeldSubscription(
    PlanPlatform platform, BillingStatus? status) {
  final own = ownInForceSubscription(platform, status);
  return own != null && !_isLiveStatus(own.status) ? own : null;
}

String _storeName(String store) => store == kAppStore ? 'App Store' : 'Google Play';

/// The line above Manage subscription for a held subscription, or null.
String? ownHeldNotice(PlanPlatform platform, BillingStatus? status) {
  final held = ownHeldSubscription(platform, status);
  if (held == null) return null;
  final where = _storeName(held.store);
  return held.status == 'paused'
      ? 'Your subscription is paused in $where'
      : 'Your payment needs attention in $where';
}

/// The stores other than this device's whose subscription is running (D8,
/// D9): while there is one, no purchase is offered here.
List<String> storesLiveElsewhere(BillingStatus? status, PlanPlatform platform) {
  if (status == null) return const [];
  return {
    for (final s in liveSubscriptions(status))
      if (s.store != platform.store) s.store,
  }.toList();
}

/// D9: a plan sold elsewhere is described, never linked to.
String managedElsewhereText(String store) => switch (store) {
      kStripe =>
        'Your plan is managed on the web. Sign in at traxjourney.com to change it.',
      kAppStore =>
        'Your plan is managed in the App Store on your iPhone or iPad.',
      kPlay => 'Your plan is managed in Google Play on your Android device.',
      _ => 'Your plan is managed where you bought it.',
    };

String _whereManaged(String store) => switch (store) {
      kStripe => 'on the web at traxjourney.com',
      kAppStore => 'in the App Store on your iPhone or iPad',
      kPlay => 'in Google Play on your Android device',
      _ => 'where you bought it',
    };

/// D8: what the banner says when two subscriptions will both renew, or null.
String? duplicateNotice(BillingStatus status) {
  if (!status.duplicate) return null;
  final renewing = liveSubscriptions(status).where((s) => !s.cancelAtPeriodEnd);
  final where = [
    for (final s in renewing)
      '${s.planName.isEmpty ? s.plan : s.planName} ${_whereManaged(s.store)}',
  ];
  return 'You are paying twice: two subscriptions will both renew. Cancel the '
      'one you do not need where you bought it — ${where.join('; ')}.';
}

/// The store's own page for the subscription this device's store sold, or null
/// when it sold none (D9). Never a page of another store.
String? manageSubscriptionUrl(PlanPlatform platform, BillingStatus status) {
  if (!platform.isMobile) return null;
  final own = [...liveSubscriptions(status), ...status.subscriptions]
      .where((s) => s.store == platform.store)
      .firstOrNull;
  if (own == null) return null;
  if (platform == PlanPlatform.ios) return kAppStoreSubscriptionsUrl;
  return 'https://play.google.com/store/account/subscriptions'
      '?sku=${Uri.encodeQueryComponent(own.productId)}'
      '&package=$kAppPackageId';
}

/// A live App Store subscription that will renew: deleting the account does
/// not cancel it (D12).
bool appStoreRenews(BillingStatus? status) =>
    status != null &&
    liveSubscriptions(status)
        .any((s) => s.store == kAppStore && !s.cancelAtPeriodEnd);

/// D9 text for each store whose plan this device cannot manage.
class ManagedElsewhereNotes extends StatelessWidget {
  final BillingStatus status;
  final PlanPlatform platform;

  const ManagedElsewhereNotes(
      {super.key, required this.status, required this.platform});

  @override
  Widget build(BuildContext context) {
    final stores = storesLiveElsewhere(status, platform);
    if (stores.isEmpty) return const SizedBox.shrink();
    final style = Theme.of(context).textTheme.bodySmall;
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          for (final store in stores)
            Text(managedElsewhereText(store), style: style),
        ],
      ),
    );
  }
}

/// D8: "you are paying twice", on the plan page and the Settings card.
class DuplicateBanner extends StatelessWidget {
  final BillingStatus status;

  const DuplicateBanner({super.key, required this.status});

  @override
  Widget build(BuildContext context) {
    final text = duplicateNotice(status);
    if (text == null) return const SizedBox.shrink();
    final theme = Theme.of(context);
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: theme.colorScheme.errorContainer,
        borderRadius: BorderRadius.circular(12),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.warning_amber_rounded,
              size: 20, color: theme.colorScheme.onErrorContainer),
          const SizedBox(width: 10),
          Expanded(
            child: Text(text,
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.onErrorContainer)),
          ),
        ],
      ),
    );
  }
}

/// The tiers of a catalogue and what each one does when chosen, on any
/// platform: Stripe on the web, the device's store on a phone, text where
/// nothing can be bought here. Shared by the plan page and the upgrade sheet so
/// the two cannot offer different things.
class PlanChoices extends StatefulWidget {
  final List<PlanInfo> plans;

  /// `/me`; null when it did not load.
  final BillingStatus? status;

  /// The plan in force, as the caller names it.
  final String currentPlan;

  /// A subscription is running, so Stripe *moves* it and Free means cancel.
  final bool subscribed;
  final String? recommendedId;
  final PlanPlatform platform;

  /// Stripe: the plan being started, and the tap.
  final String? busyPlan;
  final void Function(PlanInfo plan) onChoose;

  /// A store purchase or tier change was handed to the store.
  final VoidCallback? onStoreStarted;

  PlanChoices({
    super.key,
    required this.plans,
    required this.status,
    required this.currentPlan,
    required this.subscribed,
    this.recommendedId,
    PlanPlatform? platform,
    this.busyPlan,
    required this.onChoose,
    this.onStoreStarted,
  }) : platform = platform ?? PlanPlatform.current;

  @override
  State<PlanChoices> createState() => _PlanChoicesState();
}

class _PlanChoicesState extends State<PlanChoices> {
  Future<Map<String, StoreProduct>>? _products;
  String? _busy;
  String? _failure;

  PlanPlatform get _platform => widget.platform;

  Future<Map<String, StoreProduct>> _loadProducts(PurchaseSync sync) {
    final ids = {
      for (final p in widget.plans)
        if (p.storeProducts[_platform.store] case final id? when id.isNotEmpty)
          id,
    };
    return sync.store.products(ids).then<Map<String, StoreProduct>>(
          (list) => {for (final p in list) p.id: p},
          onError: (Object _) => <String, StoreProduct>{},
        );
  }

  /// The running subscription of this device's store, the one a tier change
  /// moves.
  StoreSubscriptionInfo? get _ownLive {
    final own = ownInForceSubscription(_platform, widget.status);
    return own != null && _isLiveStatus(own.status) ? own : null;
  }

  /// The tier that is current here. On a phone it is the device store's own
  /// running subscription's plan: `status.plan` can be an admin grant or
  /// another store's plan. A held (unpaid or paused) one grants nothing, so
  /// it is not current here, though it still blocks buying.
  String get _current => _ownLive?.plan ?? widget.currentPlan;

  Future<void> _startStore(PlanInfo plan, StoreProduct product) async {
    final sync = purchaseSync;
    final status = widget.status;
    if (sync == null || status == null) return;
    setState(() {
      _busy = plan.id;
      _failure = null;
    });
    try {
      final from = _ownLive;
      final bool started;
      if (from == null) {
        started = await sync.buy(product, account: status);
      } else {
        final ids = widget.plans.map((p) => p.id).toList();
        final up = ids.indexOf(plan.id) > ids.indexOf(_current);
        started = await sync.changeTier(
          product,
          fromProductId: from.productId,
          change: up ? TierChange.upgrade : TierChange.downgrade,
          account: status,
        );
      }
      if (started) {
        widget.onStoreStarted?.call();
      } else if (mounted) {
        setState(() => _failure = 'Could not start the purchase.');
      }
    } on NoSubscriptionOnDevice {
      if (mounted) {
        setState(() => _failure = 'This store account has no subscription to '
            'change. Manage it from the account that bought it.');
      }
    } catch (_) {
      if (mounted) {
        setState(() =>
            _failure = 'Could not start the purchase. Please try again.');
      }
    } finally {
      if (mounted) setState(() => _busy = null);
    }
  }

  Future<void> _restore() async {
    setState(() => _failure = null);
    try {
      await purchaseSync?.restore();
    } catch (_) {
      if (mounted) {
        setState(() =>
            _failure = 'Could not restore purchases. Please try again.');
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final channel = planChannel(_platform, widget.status);
    if (channel == PlanChannel.unavailable) {
      return Text("Plans can't be bought in this app",
          style: Theme.of(context).textTheme.bodyMedium);
    }
    final blocked = storesLiveElsewhere(widget.status, _platform).isNotEmpty ||
        ownHeldSubscription(_platform, widget.status) != null;
    if (channel == PlanChannel.stripe) return _stripe(blocked);
    return _store(context, blocked);
  }

  Widget _stripe(bool blocked) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final plan in widget.plans)
            PlanTile(
              plan: plan,
              isCurrent: plan.id == widget.currentPlan,
              isRecommended: plan.id == widget.recommendedId,
              busy: widget.busyPlan == plan.id,
              // Free is not something you buy — but a subscriber can move down
              // to it, which means ending the subscription. A plan sold by a
              // store is changed there, never here (D9).
              action: blocked || plan.id == widget.currentPlan
                  ? null
                  : plan.isFree
                      ? (widget.subscribed ? 'Cancel subscription' : null)
                      : 'Choose ${plan.name}',
              onChoose: () => widget.onChoose(plan),
            ),
        ],
      );

  Widget _store(BuildContext context, bool blocked) {
    final theme = Theme.of(context);
    final sync = purchaseSync!;
    final loading = blocked ? null : (_products ??= _loadProducts(sync));
    return FutureBuilder<Map<String, StoreProduct>>(
      future: loading,
      builder: (context, snapshot) {
        if (!blocked && snapshot.connectionState != ConnectionState.done) {
          return const Padding(
            padding: EdgeInsets.all(24),
            child: Center(child: CircularProgressIndicator()),
          );
        }
        final products = snapshot.data ?? const <String, StoreProduct>{};
        StoreProduct? productOf(PlanInfo p) =>
            products[p.storeProducts[_platform.store]];
        final offered = [
          for (final p in widget.plans)
            if (!p.isFree && productOf(p) != null) (p, productOf(p)!),
        ];
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (final plan in widget.plans)
              PlanTile(
                plan: plan,
                isCurrent: plan.id == _current,
                isRecommended: plan.id == widget.recommendedId,
                busy: _busy == plan.id,
                // The store's price, never ours (D13).
                priceText: plan.isFree
                    ? null
                    : (productOf(plan) == null
                        ? ''
                        : '${productOf(plan)!.price} / month'),
                // A store subscription is ended in the store (Manage
                // subscription), so Free offers nothing here.
                action: blocked ||
                        plan.isFree ||
                        plan.id == _current ||
                        productOf(plan) == null
                    ? null
                    : 'Choose ${plan.name}',
                onChoose: () => _startStore(plan, productOf(plan)!),
              ),
            if (!blocked && offered.isEmpty)
              Text('The store is not available right now.',
                  style: theme.textTheme.bodySmall),
            if (_failure != null) ...[
              Text(_failure!,
                  style: theme.textTheme.bodySmall
                      ?.copyWith(color: theme.colorScheme.error)),
              const SizedBox(height: 8),
            ],
            _ProblemText(problem: sync.problem),
            if (!blocked && offered.isNotEmpty)
              _StoreDisclosure(platform: _platform, lines: [
                for (final (plan, product) in offered)
                  '${plan.name}: ${product.price} per month',
              ]),
            const SizedBox(height: 8),
            Align(
              alignment: Alignment.centerLeft,
              child: OutlinedButton.icon(
                style: OutlinedButton.styleFrom(minimumSize: const Size(0, 40)),
                onPressed: _restore,
                icon: const Icon(Icons.restore, size: 18),
                label: const Text('Restore purchases'),
              ),
            ),
          ],
        );
      },
    );
  }
}

/// The last purchase problem the sync reported, in words.
class _ProblemText extends StatelessWidget {
  final ValueListenable<PurchaseProblem?> problem;

  const _ProblemText({required this.problem});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return ValueListenableBuilder<PurchaseProblem?>(
      valueListenable: problem,
      builder: (context, value, _) => value == null
          ? const SizedBox.shrink()
          : Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Text(value.message,
                  style: theme.textTheme.bodySmall
                      ?.copyWith(color: theme.colorScheme.error)),
            ),
    );
  }
}

/// App Review (3.1.2) and Play policy: what is bought, for how long, at what
/// price, that it renews until cancelled and how to cancel, with the terms and
/// the privacy policy one tap away (D13).
class _StoreDisclosure extends StatelessWidget {
  final PlanPlatform platform;

  /// One "Tier 1: €2.99 per month" line per plan on offer.
  final List<String> lines;

  const _StoreDisclosure({required this.platform, required this.lines});

  @override
  Widget build(BuildContext context) {
    final style = Theme.of(context).textTheme.bodySmall;
    final how = platform == PlanPlatform.ios
        ? 'Payment is charged to your Apple ID account. It renews '
            'automatically unless cancelled at least 24 hours before the end '
            'of the month. Cancel in your App Store account settings.'
        : 'Payment is charged to your Google Play account. Cancel any time in '
            'Google Play under Payments & subscriptions.';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('Subscriptions renew every month until you cancel.', style: style),
        for (final line in lines) Text(line, style: style),
        Text(how, style: style),
        const SizedBox(height: 4),
        Wrap(
          crossAxisAlignment: WrapCrossAlignment.center,
          spacing: 12,
          children: [
            LegalLink(
                label: 'Terms of Service',
                path: kTermsOfServicePath,
                style: style),
            LegalLink(
                label: 'Privacy Policy', path: kPrivacyPolicyPath, style: style),
          ],
        ),
      ],
    );
  }
}
