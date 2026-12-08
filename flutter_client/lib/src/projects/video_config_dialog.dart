/// Dialog for requesting a trip video (docs/plans/TRIP_VIDEO_PLAN.md, U7): pick a
/// length (30/60/90 s, D11), a resolution the plan allows (D10) and a camera
/// (docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md, D1), see the monthly quota (D3), then
/// create. Renders a [VideoRequestNotifier] and runs
/// its consent step (D2) through [showVideoConsentDialog]. A Preview button
/// shows a low-resolution animation of the chosen settings first
/// (docs/plans/VIDEO_PREVIEW_PLAN.md, U4). Above the length, "Full trip" or
/// "Selection only"; under it, a "Real-time" pace in seconds per day with
/// the length it gives (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, D12). With
/// Overview and "Selection only", under the cameras, the framing (Selection
/// or Whole trip) and the faded rest of the trip
/// (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md, D9). Under the resolution, Wide
/// or Mobile when the server makes both (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md,
/// D7).
///
/// The plan is loaded once (docs/plans/VIDEO_PLAN_ONCE_PLAN.md, D1): the scope
/// and the overview options switch locally, and consent is asked only by
/// Preview and Create (D3). Once a plan is there the options never give way
/// to a spinner (D6): while consent is asked, tracks are decrypted, the plan
/// is fetched again or the video is created, they stay where they are,
/// disabled, with one progress line above the buttons, and the scroll
/// position is kept. Only the first plan's wait is a lone spinner.
///
/// Pops itself when the job has started (handing the id to [onStarted]).
/// Declining consent goes back to the options (D7). It can't be closed while
/// the job is being created: the server would make (and charge) a job
/// nobody is shown.
library;

import 'package:material_ui/material_ui.dart';

import '../api/client.dart';
import '../api/video_api.dart';
import '../billing/upgrade_sheet.dart';
import '../core/brand.dart';
import '../core/design_tokens.dart' show kWarning, kWarningDark;
import '../core/project_ref.dart';
import 'video_consent_dialog.dart';
import 'video_job_notifier.dart';
import 'video_preview_image.dart';
import 'video_selection.dart';

/// The tallest a Mobile preview is drawn (MOBILE_VIDEO_FORMAT_PLAN D5).
const _kPortraitPreviewMaxHeight = 360.0;

/// The lone spinner shown until the first plan is there (D6), and only then.
const kVideoPlanLoadingKey = ValueKey('video-plan-loading');

class VideoConfigDialog extends StatefulWidget {
  final ProjectRef projectRef;
  final List<Map<String, dynamic>> Function() activities;
  final void Function(int jobId) onStarted;

  /// What the trip view had selected (see [videoSelection]); null disables
  /// "Selection only".
  final VideoSelection? selection;

  /// Injectable for tests; production uses the shared [api] singleton.
  final ApiClient? client;
  final FieldRevealer? reveal;
  final TrackFetcher? fetchTrack;

  /// The preview's clock and poll wait; injectable for tests.
  final DateTime Function()? now;
  final Future<void> Function(Duration)? wait;

  const VideoConfigDialog({
    super.key,
    required this.projectRef,
    required this.activities,
    required this.onStarted,
    this.selection,
    this.client,
    this.reveal,
    this.fetchTrack,
    this.now,
    this.wait,
  });

  @override
  State<VideoConfigDialog> createState() => _VideoConfigDialogState();
}

class _VideoConfigDialogState extends State<VideoConfigDialog> {
  late final VideoRequestNotifier _n = VideoRequestNotifier(
    ref: widget.projectRef,
    activities: widget.activities,
    client: widget.client,
    reveal: widget.reveal,
    fetchTrack: widget.fetchTrack,
    selection: widget.selection,
    now: widget.now,
    wait: widget.wait,
  );

  /// Set once this dialog pops itself. A preview still polling then must not
  /// act on the phase: the dialog stays mounted through its exit animation,
  /// and a second pop would close the screen under it.
  bool _closed = false;

  /// Whether the consent dialog is up.
  bool _asking = false;

  @override
  void initState() {
    super.initState();
    _run(_n.loadPlan);
  }

  @override
  void dispose() {
    _n.dispose();
    super.dispose();
  }

  /// Runs [step], then whatever the phase it ends in asks of the UI.
  Future<void> _run(Future<void> Function() step) async {
    await step();
    if (!mounted || _closed) return;
    switch (_n.phase) {
      case VideoRequestPhase.consentNeeded:
        // A preview can end while another step's consent is being asked.
        if (_asking) return;
        _asking = true;
        final ok = await showVideoConsentDialog(context,
            activityCount: _n.consentIds.length,
            boundsCount: _n.boundsToAsk.length);
        _asking = false;
        if (!mounted || _closed) return;
        if (ok) {
          await _run(_n.acceptConsent);
        } else {
          // Back to the options, nothing sent (D7).
          _n.declineConsent();
        }
      case VideoRequestPhase.started:
        _closed = true;
        Navigator.of(context).pop();
        widget.onStarted(_n.jobId!);
      default:
        break;
    }
  }

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: _n,
      builder: (context, _) {
        final submitting = _n.phase == VideoRequestPhase.submitting;
        return PopScope(
          canPop: !submitting,
          child: AlertDialog(
            title: const Text('Create video'),
            content: SizedBox(
              width: 380,
              // The scroll view stays first in this column whatever the
              // phase, so its position survives each one (D6).
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Flexible(child: SingleChildScrollView(child: _body(context))),
                  if (_busy && _n.plan != null) _progressLine(context),
                ],
              ),
            ),
            actions: [
              TextButton(
                onPressed:
                    submitting ? null : () => Navigator.of(context).pop(),
                child: const Text('Cancel'),
              ),
              FilledButton(
                onPressed: _n.canSubmit ? () => _run(_n.submit) : null,
                child: const Text('Create video'),
              ),
            ],
          ),
        );
      },
    );
  }

  /// A step is running: the options are drawn disabled (D6).
  bool get _busy => switch (_n.phase) {
        VideoRequestPhase.loading ||
        VideoRequestPhase.consentNeeded ||
        VideoRequestPhase.submitting ||
        VideoRequestPhase.started =>
          true,
        _ => false,
      };

  /// The line above the buttons while a step runs with the options shown:
  /// how many tracks are decrypted while a consent is carried out, else a
  /// small spinner alone (D6).
  Widget _progressLine(BuildContext context) {
    final theme = Theme.of(context);
    final done = _n.consentProgress;
    return Padding(
      padding: const EdgeInsets.only(top: 12),
      child: Row(
        children: [
          const SizedBox(
            width: 16,
            height: 16,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
          if (done != null) ...[
            const SizedBox(width: 10),
            Expanded(
              child: Text(
                  'Decrypting tracks on this device: '
                  '$done of ${_n.consentDecryptCount}',
                  style: theme.textTheme.bodyMedium),
            ),
          ],
        ],
      ),
    );
  }

  Widget _body(BuildContext context) {
    final theme = Theme.of(context);
    switch (_n.phase) {
      case VideoRequestPhase.loading:
      case VideoRequestPhase.submitting:
      case VideoRequestPhase.consentNeeded:
      case VideoRequestPhase.started:
        // The lone spinner only until the first plan (D6); after it, the
        // options stay, disabled, with what the plan says can't be made.
        if (_n.plan == null) {
          return const Padding(
            key: kVideoPlanLoadingKey,
            padding: EdgeInsets.all(24),
            child: Center(child: CircularProgressIndicator()),
          );
        }
        final plan = _n.plan!;
        final notice = !plan.available
            ? _unavailableNotice(context)
            : plan.quota.exhausted
                ? _noneLeftNotice(context)
                : null;
        return notice == null
            ? _options(context)
            : _optionsUnder(context, notice);
      case VideoRequestPhase.unavailable:
        return _optionsUnder(context, _unavailableNotice(context));
      case VideoRequestPhase.noneLeft:
        return _optionsUnder(context, _noneLeftNotice(context));
      case VideoRequestPhase.error:
        return Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // A full trip that fails (a track this device can't decrypt) can
            // still switch to the selection, and try again.
            if (_n.canSelectOnly) ...[
              _scope(context),
              const SizedBox(height: 16),
            ],
            _notice(context, Icons.error_outline,
                _n.errorMessage ?? 'Something went wrong.',
                color: theme.colorScheme.error),
            const SizedBox(height: 8),
            OutlinedButton(
              onPressed: () => _run(_n.loadPlan),
              child: const Text('Try again'),
            ),
          ],
        );
      case VideoRequestPhase.quotaExceeded:
      case VideoRequestPhase.ready:
        return _options(context);
    }
  }

  Widget _unavailableNotice(BuildContext context) => _notice(
        context,
        Icons.cloud_off_outlined,
        "Video rendering isn't available right now. Please try again later.",
      );

  Widget _noneLeftNotice(BuildContext context) {
    final q = _n.quota;
    return _notice(
      context,
      Icons.workspace_premium_outlined,
      q?.limit == null
          ? 'You have no videos left this month.'
          : "You've used all ${q!.limit} video${q.limit == 1 ? '' : 's'} "
              'your plan includes this month.',
      color: Theme.of(context).brightness == Brightness.dark
          ? kWarningDark
          : kWarning,
    );
  }

  /// [notice] with the options under it, so a preview can still be made when
  /// no video can (previews are free, D3); [notice] alone without a plan.
  Widget _optionsUnder(BuildContext context, Widget notice) {
    if (_n.plan == null) return notice;
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [notice, const SizedBox(height: 16), _options(context)],
    );
  }

  Widget _notice(BuildContext context, IconData icon, String text,
      {Color? color}) {
    final theme = Theme.of(context);
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, size: 20, color: color ?? theme.colorScheme.outline),
        const SizedBox(width: 10),
        Expanded(child: Text(text, style: theme.textTheme.bodyMedium)),
      ],
    );
  }

  Widget _options(BuildContext context) {
    final theme = Theme.of(context);
    final plan = _n.plan;
    if (plan == null) return const SizedBox.shrink();
    final quota = plan.quota;
    final dark = theme.brightness == Brightness.dark;
    final quotaError = _n.quotaError;
    // A scope with no leg is pending: an encrypted trip planned without its
    // geometry (D4), or a selection that can't be made (D5). Its clip counts
    // are 0, not real.
    final clipsKnown = _n.legs > 0;
    // While a step runs no control reacts (D6).
    final locked = _busy;

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        _scope(context),
        const SizedBox(height: 16),
        Text('Length', style: theme.textTheme.titleSmall),
        const SizedBox(height: 8),
        SegmentedButton<int>(
          segments: [
            for (final s in plan.lengths)
              ButtonSegment(
                value: s,
                label: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Text('$s s'),
                    if (clipsKnown && _n.clipCounts[s] != null)
                      Text(_clips(_n.clipCounts[s]!),
                          style: theme.textTheme.labelSmall),
                  ],
                ),
              ),
          ],
          selected: {_n.lengthS},
          showSelectedIcon: false,
          // Real-time sets the length from the days instead (D12).
          onSelectionChanged:
              locked || _n.realTime ? null : (s) => _n.setLength(s.first),
        ),
        _realTime(context),
        const SizedBox(height: 16),
        Text('Resolution', style: theme.textTheme.titleSmall),
        const SizedBox(height: 8),
        if (plan.resolutions.isNotEmpty)
          SegmentedButton<int>(
            segments: [
              for (final h in plan.resolutions)
                ButtonSegment(value: h, label: Text('${h}p')),
            ],
            selected: {_n.height ?? plan.resolutions.last},
            showSelectedIcon: false,
            onSelectionChanged: locked ? null : (s) => _n.setHeight(s.first),
          ),
        if (!plan.resolutions.contains(1080)) ...[
          const SizedBox(height: 4),
          Text('1080p is available on paid plans.',
              style: theme.textTheme.bodySmall),
        ],
        if (_n.canChooseFormat) _format(context),
        const SizedBox(height: 16),
        Text('Camera', style: theme.textTheme.titleSmall),
        const SizedBox(height: 8),
        RadioGroup<String>(
          groupValue: _n.cameraChoice,
          onChanged: (v) {
            if (v != null) _n.setCamera(v);
          },
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              for (final (value, label, desc) in _cameras)
                RadioListTile<String>(
                  value: value,
                  enabled: !locked,
                  contentPadding: EdgeInsets.zero,
                  title: Text(label),
                  subtitle: Text(desc, style: theme.textTheme.bodySmall),
                ),
            ],
          ),
        ),
        if (_n.cameraChoice == 'fixed')
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            title: Text('Zoom out for flights and long legs',
                style: theme.textTheme.bodyMedium),
            value: _n.fixedZoomOut,
            onChanged: locked ? null : _n.setFixedZoomOut,
          ),
        if (_n.canOverviewOptions) _overviewOptions(context),
        if (_n.canChooseBrandMark)
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            title: Text('Show the $kAppName mark',
                style: theme.textTheme.bodyMedium),
            value: _n.brandMark,
            onChanged: _busy ? null : _n.setBrandMark,
          ),
        const SizedBox(height: 8),
        _preview(context),
        const SizedBox(height: 16),
        Text(_quotaLine(quota), style: theme.textTheme.bodyMedium),
        if (_n.skipped > 0) ...[
          const SizedBox(height: 4),
          Text(
              '${_n.skipped} item${_n.skipped == 1 ? '' : 's'} of this '
              "trip can't be animated and will be left out.",
              style: theme.textTheme.bodySmall),
        ],
        if (_n.consentedCount > 0) ...[
          const SizedBox(height: 4),
          Text(
              'Includes ${_n.consentedCount} decrypted '
              'track${_n.consentedCount == 1 ? '' : 's'}, deleted after the '
              'render.',
              style: theme.textTheme.bodySmall),
        ],
        if (_n.sendsTripBounds) ...[
          const SizedBox(height: 4),
          Text("Includes your trip's extent, deleted after the render.",
              style: theme.textTheme.bodySmall),
        ],
        const SizedBox(height: 8),
        Text("We'll email you a link when your video is ready.",
            style: theme.textTheme.bodySmall),
        if (quotaError != null) ...[
          const SizedBox(height: 16),
          _notice(context, Icons.workspace_premium_outlined, quotaError.detail,
              color: dark ? kWarningDark : kWarning),
          const SizedBox(height: 8),
          OutlinedButton(
            onPressed:
                locked ? null : () => showUpgradeSheet(context, quotaError),
            child: const Text('See plans'),
          ),
        ],
      ],
    );
  }

  /// The Preview button, where the preview is, and the preview itself once
  /// made (D9): greyed with a note when the settings changed since.
  Widget _preview(BuildContext context) {
    final theme = Theme.of(context);
    final bytes = _n.previewBytes;
    final outOfDate = _n.previewOutOfDate;
    final status = _previewStatus();
    final failed = switch (_n.previewPhase) {
      VideoPreviewPhase.failed ||
      VideoPreviewPhase.busy ||
      VideoPreviewPhase.tooLong ||
      VideoPreviewPhase.rateLimited ||
      VideoPreviewPhase.unavailable ||
      VideoPreviewPhase.error =>
        true,
      _ => false,
    };
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        OutlinedButton.icon(
          onPressed: _n.canPreview ? () => _run(_n.preview) : null,
          icon: const Icon(Icons.play_circle_outline),
          label: const Text('Preview'),
        ),
        if (_n.previewIsPartial) ...[
          const SizedBox(height: 4),
          Text('Preview shows the first $kPreviewMaxLengthS s',
              style: theme.textTheme.bodySmall),
        ],
        if (status != null) ...[
          const SizedBox(height: 8),
          if (_n.previewInFlight)
            Row(
              children: [
                const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
                const SizedBox(width: 10),
                Expanded(
                    child: Text(status, style: theme.textTheme.bodySmall)),
              ],
            )
          else
            _notice(context, failed ? Icons.error_outline : Icons.info_outline,
                status,
                color: failed ? theme.colorScheme.error : null),
        ],
        if (bytes != null) ...[
          const SizedBox(height: 8),
          _previewBox(
            portrait: _n.previewSettings?.format == 'mobile',
            child: ClipRRect(
              borderRadius: BorderRadius.circular(8),
              child: ColoredBox(
                color: theme.colorScheme.surfaceContainerHighest,
                child: VideoPreviewImage(bytes: bytes, dimmed: outOfDate),
              ),
            ),
          ),
          const SizedBox(height: 4),
          Text(
              outOfDate
                  ? 'Preview is for the previous settings'
                  : 'Low-resolution preview',
              style: theme.textTheme.bodySmall),
        ],
      ],
    );
  }

  /// The preview's box, in the shape of the format the shown preview was
  /// made in, not the one selected, so an out-of-date preview keeps its own
  /// shape (MOBILE_VIDEO_FORMAT_PLAN D5, review R1-4). A portrait box is at
  /// most [_kPortraitPreviewMaxHeight] tall, centred, so it doesn't push the
  /// rest of the dialog off a phone screen.
  Widget _previewBox({required bool portrait, required Widget child}) {
    if (!portrait) return AspectRatio(aspectRatio: 16 / 9, child: child);
    return Center(
      child: ConstrainedBox(
        constraints:
            const BoxConstraints(maxHeight: _kPortraitPreviewMaxHeight),
        child: AspectRatio(aspectRatio: 9 / 16, child: child),
      ),
    );
  }

  /// Wide (16:9) or Mobile (9:16), at the resolution chosen above
  /// (MOBILE_VIDEO_FORMAT_PLAN D7). Shown only to a server that makes Mobile
  /// videos (D1).
  Widget _format(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const SizedBox(height: 16),
        Text('Format', style: theme.textTheme.titleSmall),
        const SizedBox(height: 8),
        SegmentedButton<String>(
          segments: const [
            ButtonSegment(value: 'wide', label: Text('Wide')),
            ButtonSegment(value: 'mobile', label: Text('Mobile')),
          ],
          selected: {_n.format},
          showSelectedIcon: false,
          onSelectionChanged: _busy ? null : (s) => _n.setFormat(s.first),
        ),
      ],
    );
  }

  /// What a selection's Overview frames, and whether the rest of the trip
  /// is drawn faded (VIDEO_OVERVIEW_FRAMING_PLAN D9). Local choices: Preview
  /// and Create ask the consent they need (VIDEO_PLAN_ONCE_PLAN D2).
  Widget _overviewOptions(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const SizedBox(height: 8),
        Text('Frame', style: theme.textTheme.titleSmall),
        const SizedBox(height: 8),
        SegmentedButton<String>(
          segments: const [
            ButtonSegment(value: 'selection', label: Text('Selection')),
            ButtonSegment(value: 'trip', label: Text('Whole trip')),
          ],
          selected: {_n.overviewFramingTrip ? 'trip' : 'selection'},
          showSelectedIcon: false,
          onSelectionChanged: _busy
              ? null
              : (s) => _n.setOverviewFramingTrip(s.first == 'trip'),
        ),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: Text('Show the rest of the trip, faded',
              style: theme.textTheme.bodyMedium),
          value: _n.overviewFaded,
          onChanged: _busy ? null : _n.setOverviewFaded,
        ),
      ],
    );
  }

  /// "Full trip" or "Selection only" with its day count (D12); the latter
  /// disabled when nothing is selected or the server is older than it
  /// (review U6R1-4, VIDEO_PLAN_ONCE_PLAN D8). Choosing reads the other
  /// scope from the plan (D1). Under it, why the selection can't be made,
  /// while it is chosen (D5).
  Widget _scope(BuildContext context) {
    final theme = Theme.of(context);
    final n = _n.selection?.days.length ?? 0;
    final button = SegmentedButton<bool>(
      segments: [
        const ButtonSegment(value: false, label: Text('Full trip')),
        ButtonSegment(
          value: true,
          enabled: _n.canSelectOnly,
          label: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Text('Selection only'),
              if (n > 0)
                Text('$n day${n == 1 ? '' : 's'}',
                    style: theme.textTheme.labelSmall),
            ],
          ),
        ),
      ],
      selected: {_n.selectionOnly},
      showSelectedIcon: false,
      // Narrower padding keeps "Selection only" on one line at 360 dp.
      style: SegmentedButton.styleFrom(
          padding: const EdgeInsets.symmetric(horizontal: 8)),
      onSelectionChanged:
          _busy ? null : (s) => _n.setSelectionOnly(s.first),
    );
    final plan = _n.plan;
    final olderServer =
        plan?.lengthOptions == false || plan?.bothScopes == false;
    final error = _n.selectionError;
    if (!olderServer && error == null) return button;
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        button,
        if (olderServer) ...[
          const SizedBox(height: 4),
          Text('Selection only needs a newer server.',
              style: theme.textTheme.bodySmall),
        ],
        if (error != null) ...[
          const SizedBox(height: 8),
          _notice(
              context,
              Icons.error_outline,
              error.message.isEmpty
                  ? "This selection can't be made into a video."
                  : error.message,
              color: theme.colorScheme.error),
        ],
      ],
    );
  }

  /// The "Real-time" checkbox and, when on, the seconds-per-day stepper and
  /// the length the plan gives for it (D12). Off, it says why: an older
  /// server, a selection that can't be made (VIDEO_PLAN_ONCE_PLAN D5), a
  /// scope planned without an encrypted trip's tracks and no day known (no
  /// leg known, like the clip counts; review U6R1-1), or nothing dated.
  Widget _realTime(BuildContext context) {
    final theme = Theme.of(context);
    final s = _n.secondsPerDay;
    final steps = kSecondsPerDaySteps;
    final i = steps.indexOf(s);
    final plan = _n.plan;
    final locked = _busy;
    final String subtitle;
    if (_n.canRealTime) {
      subtitle = 'Every day gets the same time.';
    } else if (plan?.lengthOptions == false) {
      subtitle = 'Needs a newer server.';
    } else if (_n.selectionError != null) {
      subtitle = 'Not available for this selection.';
    } else if (_n.legs == 0) {
      subtitle = "Available once this trip's tracks are decrypted: make a "
          'preview first.';
    } else {
      subtitle = 'Needs dates, and nothing here is dated.';
    }
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        CheckboxListTile(
          contentPadding: EdgeInsets.zero,
          controlAffinity: ListTileControlAffinity.leading,
          title: const Text('Real-time'),
          subtitle: Text(subtitle, style: theme.textTheme.bodySmall),
          value: _n.realTime,
          onChanged: !locked && _n.canRealTime
              ? (v) => _n.setRealTime(v ?? false)
              : null,
        ),
        if (_n.realTime) ...[
          Row(
            children: [
              IconButton(
                tooltip: 'Fewer seconds per day',
                icon: const Icon(Icons.remove),
                onPressed: !locked && i > 0
                    ? () => _n.setSecondsPerDay(steps[i - 1])
                    : null,
              ),
              Text('${_secondsText(s)} per day',
                  style: theme.textTheme.bodyMedium),
              IconButton(
                tooltip: 'More seconds per day',
                icon: const Icon(Icons.add),
                onPressed: !locked && i >= 0 && i < steps.length - 1
                    ? () => _n.setSecondsPerDay(steps[i + 1])
                    : null,
              ),
            ],
          ),
          _lengthLine(context),
        ],
      ],
    );
  }

  /// The real-time video's length, from the plan: "47 s", "10 s (minimum)",
  /// or too long, when Create and Preview are off (D6).
  Widget _lengthLine(BuildContext context) {
    final theme = Theme.of(context);
    final length = _n.videoLengthS;
    if (length == null) {
      return Text('Too long — max $kVideoMaxLengthS s',
          style: theme.textTheme.bodyMedium
              ?.copyWith(color: theme.colorScheme.error));
    }
    final minimum = length <= kVideoLengths.first;
    return Text(
        'Video length: ${_secondsText(length)}${minimum ? ' (minimum)' : ''}',
        style: theme.textTheme.bodyMedium);
  }

  /// "47 s", "0.5 s", "12.3 s": whole seconds without a decimal.
  static String _secondsText(double s) {
    final whole = s.roundToDouble();
    return (s - whole).abs() < 0.05
        ? '${whole.toInt()} s'
        : '${s.toStringAsFixed(1)} s';
  }

  /// The line under the Preview button, or null when there is nothing to say.
  String? _previewStatus() {
    switch (_n.previewPhase) {
      case VideoPreviewPhase.idle:
      case VideoPreviewPhase.done:
        return null;
      case VideoPreviewPhase.requesting:
        return 'Asking for a preview…';
      case VideoPreviewPhase.pending:
        return 'Waiting for a worker…';
      case VideoPreviewPhase.running:
        return 'Rendering preview…';
      case VideoPreviewPhase.failed:
        return "The preview couldn't be made — try again";
      case VideoPreviewPhase.busy:
        return 'Workers are busy — try again later';
      case VideoPreviewPhase.tooLong:
        return 'The preview took too long — try again';
      case VideoPreviewPhase.rateLimited:
        final s = _n.previewRetryAfterS;
        if (s == null) return 'Too many previews — try again later';
        final min = (s / 60).ceil().clamp(1, 60);
        return 'Too many previews — try again in $min min';
      case VideoPreviewPhase.unavailable:
        return 'Preview unavailable';
      case VideoPreviewPhase.error:
        return _n.previewError ?? 'Could not make the preview. Please try again.';
    }
  }

  /// Camera choices: the notifier's value, the title and the one-line
  /// description shown under it.
  static const _cameras = [
    ('variable', 'Follow', 'Zooms in and out to follow each leg.'),
    ('overview', 'Overview', 'Shows the whole trip; only the marker moves.'),
    ('fixed', 'Fixed zoom', 'Follows the route at one zoom level.'),
  ];

  static String _clips(int n) => '$n clip${n == 1 ? '' : 's'}';

  static String _quotaLine(VideoQuota q) {
    if (q.unlimited) return 'Unlimited videos on your plan.';
    final left = q.remaining ?? 0;
    return '$left of ${q.limit} video${q.limit == 1 ? '' : 's'} left this month.';
  }
}
