/// A refusal that is about someone else's account (#716).
///
/// A companion on a trip is refused by the trip *owner's* plan. Buying a plan
/// cannot lift that, and the server's `detail` is written to the payer ("your
/// plan covers …", "Upgrade …"), so this says in the client's own words whose
/// limit it is and offers no purchase.
library;

import 'package:material_ui/material_ui.dart';

import 'billing_service.dart';

String _plural(int n, String one, String many) => n == 1 ? one : many;

/// One neutral line saying what the owner's plan allows, composed from the
/// refusal's numbers — never from its `detail`.
String ownerLimitLine(QuotaError error) {
  final limit = error.limit;
  switch (error.resource) {
    case 'projects':
      if (limit == null) break;
      return 'Their plan covers $limit ${_plural(limit, 'trip', 'trips')}; '
          'the account has ${error.used}.';
    case 'storage':
      return "Their plan's photo storage is full.";
    case 'trip_days':
      if (limit == null) break;
      return 'Their plan covers trips of up to $limit '
          '${_plural(limit, 'day', 'days')}.';
    case 'videos':
      if (limit == null) break;
      return 'Their plan covers $limit ${_plural(limit, 'video', 'videos')} '
          'a month.';
    case 'video_height':
      if (limit == null) break;
      return 'Their plan covers videos up to ${limit}p.';
  }
  return 'A limit of their plan has been reached.';
}

/// Tell a companion that the trip owner's plan is what stopped them.
Future<void> showOwnerLimitDialog(BuildContext context, QuotaError error) {
  return showDialog<void>(
    context: context,
    builder: (ctx) => AlertDialog(
      title: const Text('Trip owner’s limit'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('This trip’s owner has reached a limit of their plan. '
              'Only they can change it.'),
          const SizedBox(height: 12),
          Text(ownerLimitLine(error)),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(ctx).pop(),
          child: const Text('OK'),
        ),
      ],
    ),
  );
}
