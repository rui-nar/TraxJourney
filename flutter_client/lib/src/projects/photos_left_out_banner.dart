/// Photos an import left out, on the trip screens (#716, Decision 7 of
/// docs/plans/LIMIT_FEEDBACK_PLAN.md).
///
/// A photo posted by URL that the owner's storage could not take is recorded
/// by the server for thirty days, and its fetch summary counts it. This banner
/// reads that summary when the trip loads (the photo polling reads it too, so
/// it also updates when the polling ends) and says how many photos were left
/// out, with "Complete the import" — which opens the import screen, where the
/// user picks the Polarsteps trip — and, for the account that pays, "See
/// plans". It goes away when the summary has nothing left out: the photos
/// were fetched, or their records expired.
///
/// Only for those who may edit the trip; a viewer sees nothing. A request
/// that fails shows nothing: the banner is information, never an error. The
/// wording for someone who does not pay is the client's own (Decision 2),
/// never the server's `detail`, which is written to the payer.
library;

import 'package:go_router/go_router.dart';
import 'package:material_ui/material_ui.dart';

import '../api/client.dart' show api;
import '../billing/billing_service.dart';
import '../billing/owner_limit_dialog.dart';
import '../billing/upgrade_sheet.dart';
import '../core/project_ref.dart';
import 'project_notifier.dart';

/// What a plan refusal means, in one sentence: in the payer's words when
/// [own], else in neutral words about the trip owner's plan.
String limitSentence(QuotaError quota, {required bool own}) {
  if (!own) {
    return 'The trip owner has reached a limit of their plan. '
        '${ownerLimitLine(quota)}';
  }
  switch (quota.resource) {
    case 'storage':
      return 'Your photo storage is full.';
    case 'projects':
      return 'Your account holds more trips than your plan covers.';
    case 'trip_days':
      return 'This trip is longer than your plan covers.';
  }
  return 'A limit of your plan was reached.';
}

/// The banner's sentence for [count] photos left out, [quota] being the
/// refusal that still applies (null once the account has room again).
String photosLeftOutText(int count, QuotaError? quota, {required bool own}) {
  final photos =
      count == 1 ? '1 photo from your import was' : '$count photos from your import were';
  if (quota == null) return '$photos left out.';
  if (own && quota.resource == 'storage') {
    return '$photos left out: photo storage is full.';
  }
  return '$photos left out. ${limitSentence(quota, own: own)}';
}

class PhotosLeftOutBanner extends StatefulWidget {
  /// The trip screen's notifier: it holds the trip and its last summary.
  final ProjectNotifier notifier;

  /// "Complete the import". Injected in tests; defaults to opening the import
  /// screen for the trip.
  final Future<void> Function(BuildContext context)? onCompleteImport;

  /// "See plans". Injected in tests; defaults to the upgrade sheet for the
  /// refusal.
  final Future<void> Function(BuildContext context, QuotaError quota)?
      onSeePlans;

  /// Reloads [notifier]'s trip once the import screen is closed. The import
  /// screen reloads the app-wide trip notifier only; a host with a notifier of
  /// its own (the view screen) passes this, or it would keep showing the trip
  /// as it was before the import (I1-2).
  final void Function(ProjectRef ref)? reloadAfterImport;

  const PhotosLeftOutBanner({
    super.key,
    required this.notifier,
    this.onCompleteImport,
    this.onSeePlans,
    this.reloadAfterImport,
  });

  @override
  State<PhotosLeftOutBanner> createState() => _PhotosLeftOutBannerState();
}

class _PhotosLeftOutBannerState extends State<PhotosLeftOutBanner> {
  /// The trip the summary was last read for on load, so a rebuild or another
  /// notify of the same trip does not read it again.
  String? _readFor;

  @override
  void initState() {
    super.initState();
    widget.notifier.addListener(_onNotifier);
    _onNotifier();
  }

  @override
  void didUpdateWidget(PhotosLeftOutBanner oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.notifier != widget.notifier) {
      oldWidget.notifier.removeListener(_onNotifier);
      widget.notifier.addListener(_onNotifier);
      _readFor = null;
      _onNotifier();
    }
  }

  @override
  void dispose() {
    widget.notifier.removeListener(_onNotifier);
    super.dispose();
  }

  /// Read the summary once the trip has loaded, for someone who may edit it.
  void _onNotifier() {
    final n = widget.notifier;
    final ref = n.ref;
    if (ref == null || n.isLoading || n.error != null) return;
    if (!ref.canEditContent || _readFor == ref.id) return;
    _readFor = ref.id;
    n.readPhotoFetchSummary(ref);
  }

  /// Read again after the user comes back: the photos may have arrived, or
  /// the plan changed.
  void _reread() {
    final ref = widget.notifier.ref;
    if (mounted && ref != null) widget.notifier.readPhotoFetchSummary(ref);
  }

  Future<void> _complete() async {
    final ref = widget.notifier.ref;
    final custom = widget.onCompleteImport;
    if (custom != null) {
      await custom(context);
    } else {
      if (ref == null) return;
      await context.push(
          Uri(path: '/polarsteps-import', queryParameters: ref.routeParams)
              .toString());
    }
    final reload = widget.reloadAfterImport;
    final held = widget.notifier.ref;
    // Only while the host still holds the trip the import was for.
    if (mounted && reload != null && held != null && held == ref) {
      reload(held);
    }
    _reread();
  }

  Future<void> _seePlans(QuotaError quota) async {
    final custom = widget.onSeePlans;
    if (custom != null) {
      await custom(context, quota);
    } else {
      await showUpgradeSheet(context, quota);
    }
    _reread();
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: widget.notifier,
      builder: (context, _) {
        final n = widget.notifier;
        final summary = n.photoFetchSummary;
        if (n.ref?.canEditContent != true ||
            summary == null ||
            summary.leftOut <= 0) {
          return const SizedBox.shrink();
        }
        final quota = summary.quota;
        final own = quota?.isOwnAccount(api.tokenUserId) ?? true;
        return MaterialBanner(
          padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
          content: Text(photosLeftOutText(summary.leftOut, quota, own: own)),
          leading: const Icon(Icons.hide_image_outlined, size: 20),
          actions: [
            if (quota != null && own)
              TextButton(
                onPressed: () => _seePlans(quota),
                child: const Text('See plans'),
              ),
            TextButton(
              onPressed: _complete,
              child: const Text('Complete the import'),
            ),
          ],
        );
      },
    );
  }
}
