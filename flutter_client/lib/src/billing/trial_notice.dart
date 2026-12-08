/// What the app says about a trial and about the pause (#718).
///
/// Two states, one widget: a trial is running ("Tier 2 is included until 21
/// December"), or the account holds more than its plan covers and adding is
/// paused. The second wins when both are true, since it is the one that changes
/// what the user can do. Nothing is drawn when neither applies, and nothing at
/// all on a self-hosted server (billing off), which never reports either.
///
/// [TrialNotice] draws a status it is given (the plan page already has one);
/// [TrialNoticeSlot] fetches its own, for screens that have none.
library;

import 'package:go_router/go_router.dart';
import 'package:material_ui/material_ui.dart';

import '../core/design_tokens.dart';
import 'billing_service.dart';
import 'plan_widgets.dart';

/// The line for each reason `/me` can give. An unknown reason (a newer server)
/// is left out: better a shorter list than a wrong sentence.
const Map<String, String> kOverPlanReasonText = {
  'projects': 'more trips than the plan includes',
  'storage': 'more photo storage than the plan includes',
  'trip_days': 'a trip longer than the plan covers',
};

/// The words of the notice for [status], or null when there is none. Pure, so
/// the wording is testable without a widget.
({String head, List<String> reasons})? trialNoticeText(BillingStatus status) {
  if (!status.billingEnabled) return null;
  if (status.overPlan) {
    return (
      head: 'Everything you have stays available. Adding is paused because '
          'this account holds more than your plan covers:',
      reasons: [
        for (final r in status.overPlanReasons) ?kOverPlanReasonText[r],
      ],
    );
  }
  // A subscription as strong as the trial makes the trial irrelevant: do not
  // announce a plan the account does not get from it.
  final trial = status.trial;
  if (trial != null && status.trialGrantsPlan) {
    return (
      head: '${trial.label} is included until ${dayAndMonthOf(trial.endsAt)}. '
          'Nothing is charged when it ends.',
      reasons: const [],
    );
  }
  return null;
}

class TrialNotice extends StatelessWidget {
  final BillingStatus status;

  /// The "See plans" action; null hides it (the plan page is already there).
  final VoidCallback? onSeePlans;

  const TrialNotice({super.key, required this.status, this.onSeePlans});

  @override
  Widget build(BuildContext context) {
    final text = trialNoticeText(status);
    if (text == null) return const SizedBox.shrink();
    final theme = Theme.of(context);
    final paused = status.overPlan;
    // Paused is a warning, not an error: the user did nothing wrong.
    final warning =
        theme.brightness == Brightness.dark ? kWarningDark : kWarning;
    final background = paused
        ? warning.withValues(alpha: 0.12)
        : theme.colorScheme.secondaryContainer;
    final foreground =
        paused ? warning : theme.colorScheme.onSecondaryContainer;
    final style = theme.textTheme.bodySmall?.copyWith(
        color: paused ? theme.colorScheme.onSurface : foreground);
    return Container(
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: background,
        borderRadius: BorderRadius.circular(12),
        border: paused ? Border.all(color: warning) : null,
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(paused ? Icons.pause_circle_outline : Icons.card_giftcard,
              size: 20, color: foreground),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(text.head, style: style),
                for (final reason in text.reasons)
                  Padding(
                    padding: const EdgeInsets.only(top: 2),
                    child: Text('• $reason', style: style),
                  ),
                if (onSeePlans != null)
                  Align(
                    alignment: Alignment.centerLeft,
                    child: TextButton(
                      onPressed: onSeePlans,
                      child: const Text('See plans'),
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// A [TrialNotice] that reads `/me` itself, once. A request that fails draws
/// nothing: the notice is information, never a reason to show an error.
class TrialNoticeSlot extends StatefulWidget {
  /// Injected in tests; defaults to the live service.
  final BillingService? service;

  /// Opens the plan page. Injected in tests; defaults to the router.
  final VoidCallback? onSeePlans;

  const TrialNoticeSlot({super.key, this.service, this.onSeePlans});

  @override
  State<TrialNoticeSlot> createState() => _TrialNoticeSlotState();
}

class _TrialNoticeSlotState extends State<TrialNoticeSlot> {
  BillingStatus? _status;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final status = await (widget.service ?? BillingService()).status();
      if (mounted) setState(() => _status = status);
    } catch (_) {
      // Information only.
    }
  }

  @override
  Widget build(BuildContext context) {
    final status = _status;
    if (status == null) return const SizedBox.shrink();
    return TrialNotice(
      status: status,
      onSeePlans: widget.onSeePlans ?? () => context.push(kPlanRoute),
    );
  }
}
