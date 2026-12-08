/// What a dialog does after a save that failed (#716, Decision 8 of
/// docs/plans/LIMIT_FEEDBACK_PLAN.md).
///
/// A plan refusal is not a failure the user caused: the notifier records it
/// instead of setting `error` (ProjectQuotaMixin.recordQuotaException). Here
/// the dialog that made the call takes it, opens the upgrade sheet — or the
/// owner dialog, when the limit is another account's — and gets null back:
/// no banner, and the dialog stays open with its input. Any other failure
/// gives the message for the dialog's SaveErrorBanner, as before.
///
/// The refusal is taken, so one refused save opens one sheet and the next
/// save does not reopen it.
library;

import 'package:material_ui/material_ui.dart';

import '../billing/upgrade_sheet.dart';
import 'project_notifier.dart';

/// After a failed save through [notifier]: null when it was a plan refusal
/// (the sheet has been shown), otherwise `notifier.error ?? fallback`.
Future<String?> saveFailureMessage(
  BuildContext context,
  ProjectNotifier notifier,
  String fallback,
) async {
  final quota = notifier.takeQuotaError();
  if (quota != null) {
    await maybeShowUpgradeSheet(context, quota);
    return null;
  }
  return notifier.error ?? fallback;
}
