/// Consent for rendering an encrypted trip (docs/plans/TRIP_VIDEO_PLAN.md, D2).
///
/// The server can't read an encrypted activity, so a video of it needs the
/// device to send the decrypted tracks for this one render. This dialog says
/// so plainly and returns true only on an explicit "Send and continue"; any
/// other way out (Cancel, the barrier, back) is a no and sends nothing.
///
/// Framing a selection on the whole trip needs only the extent of the
/// encrypted activities outside it (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md,
/// D10): the dialog then says that only a rectangle is sent, never the tracks.
library;

import 'package:material_ui/material_ui.dart';

class VideoConsentDialog extends StatelessWidget {
  /// How many encrypted activities the server asked tracks for.
  final int activityCount;

  /// How many encrypted activities outside the selection are decrypted for
  /// the rectangle alone.
  final int boundsCount;

  const VideoConsentDialog(
      {super.key, required this.activityCount, this.boundsCount = 0});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final tracks = activityCount == 1
        ? 'its encrypted activity'
        : 'its $activityCount encrypted activities';
    final outside = boundsCount == 1
        ? 'the encrypted activity outside the selection'
        : 'the $boundsCount encrypted activities outside the selection';
    final tracksSentence =
        'This trip is end-to-end encrypted, so our server can’t draw '
        '$tracks. To include them, this device decrypts the tracks and '
        'sends them to the server for this one video.';
    final boundsSentence = activityCount == 0
        ? 'This trip is end-to-end encrypted. To frame the whole trip, this '
            'device decrypts $outside and sends only the rectangle that '
            'contains them, never their tracks.'
        : 'To frame the whole trip, it also decrypts $outside and sends only '
            'the rectangle that contains them, never their tracks.';
    final kept = activityCount == 0
        ? 'The rectangle is used only to render this video and is deleted'
        : 'They are used only to render this video and are deleted';
    return AlertDialog(
      // Both wordings together are long for a phone held sideways.
      scrollable: true,
      icon: const Icon(Icons.lock_open_outlined),
      title: Text(activityCount == 0
          ? "Send your trip's extent?"
          : 'Send decrypted tracks?'),
      content: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 380),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (activityCount > 0)
              Text(tracksSentence, style: theme.textTheme.bodyMedium),
            if (activityCount > 0 && boundsCount > 0)
              const SizedBox(height: 12),
            if (boundsCount > 0)
              Text(boundsSentence, style: theme.textTheme.bodyMedium),
            const SizedBox(height: 12),
            Text(
              '$kept as soon as it finishes or fails. Nothing else is '
              'decrypted, and the rest of your trip stays encrypted.',
              style: theme.textTheme.bodyMedium,
            ),
            const SizedBox(height: 12),
            Text(
              'If you decline, nothing is sent and no video is made.',
              style: theme.textTheme.bodySmall,
            ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('Decline'),
        ),
        FilledButton(
          onPressed: () => Navigator.of(context).pop(true),
          child: const Text('Send and continue'),
        ),
      ],
    );
  }
}

/// Shows [VideoConsentDialog]; true only when the user agreed.
Future<bool> showVideoConsentDialog(BuildContext context,
    {required int activityCount, int boundsCount = 0}) async {
  final ok = await showDialog<bool>(
    context: context,
    builder: (_) => VideoConsentDialog(
        activityCount: activityCount, boundsCount: boundsCount),
  );
  return ok == true;
}
