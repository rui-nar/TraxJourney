import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../api/client.dart' show api;
import '../billing/upgrade_sheet.dart';
import '../core/project_ref.dart';
import 'photos_left_out_banner.dart';
import 'polarsteps_import_notifier.dart';
import 'project_notifier.dart';
import 'trip_import_signal.dart';

/// Said when the wait for the photos ends at its ceiling (#716).
const kPhotosStillFetching = 'Some photos are still being fetched. They will '
    'appear on the trip when they are ready.';

/// Photos the trip has left out: the server's count, or — when it has no
/// summary (an older server) — the photo posts this run saw refused.
int _photosLeftOut(PolarstepsImportNotifier n) =>
    n.fetchSummary?.leftOut ?? n.photosRefused;

String _plural(int n, String one, String many) => n == 1 ? one : many;

/// The result of the last run in words (#716, Decision 6): memories added,
/// steps not imported with the reason grouped, photos left out. A refusal is
/// worded for the payer when [myId] is the refused account, else in the
/// client's neutral words about the owner — never the server's `detail`.
List<String> importResultLines(PolarstepsImportNotifier n, {int? myId}) {
  final quota = n.limitRefusal ?? n.fetchSummary?.quota;
  final own = quota?.isOwnAccount(myId) ?? true;
  final lines = <String>[];

  final added = n.lastRunAdded;
  lines.add(added == 0
      ? 'No memories were added.'
      : '$added ${_plural(added, 'memory', 'memories')} added.');

  final byKind = <ImportFailureKind, int>{};
  for (final f in n.failedSteps) {
    byKind[f.kind] = (byKind[f.kind] ?? 0) + 1;
  }

  final atLimit = (byKind[ImportFailureKind.planLimit] ?? 0) + n.stepsNotStarted;
  final runLimit = n.limitRefusal;
  final limitWords = runLimit != null && endsImportRun(runLimit)
      ? limitSentence(runLimit, own: own)
      : null;
  if (atLimit > 0) {
    lines.add('$atLimit ${_plural(atLimit, 'step was', 'steps were')} not '
        'imported. ${limitWords ?? 'A plan limit was reached.'}');
  }

  final outside = byKind[ImportFailureKind.outsidePlanDays] ?? 0;
  if (outside > 0) {
    lines.add('$outside ${_plural(outside, 'step was', 'steps were')} not '
        'imported: outside the days '
        '${own ? 'your plan covers' : 'the trip owner’s plan covers'}.');
  }

  final errors = byKind[ImportFailureKind.error] ?? 0;
  if (errors > 0) {
    lines.add('$errors ${_plural(errors, 'step', 'steps')} could not be '
        'imported. See Details.');
  }

  final leftOut = _photosLeftOut(n);
  if (leftOut > 0) {
    final words = atLimit > 0
        ? null
        : quota == null
            ? null
            : limitSentence(quota, own: own);
    lines.add('$leftOut ${_plural(leftOut, 'photo was', 'photos were')} left '
        'out.${words == null ? '' : ' $words'}');
  }

  final missing = n.stepsWithMissingPhotos;
  if (missing > 0) {
    lines.add('$missing ${_plural(missing, 'step has', 'steps have')} photos '
        'that could not be queued.');
  }

  if (n.photosStillFetching) lines.add(kPhotosStillFetching);
  return lines;
}

class PolarstepsImportScreen extends StatefulWidget {
  /// The trip's id, from the `?trip=` of the URL (issue #681 D4).
  final String tripId;

  const PolarstepsImportScreen({super.key, required this.tripId});

  /// Addressing for [tripId]: owner and role unknown until the trip loads
  /// (#681 D9b).
  ProjectRef get projectRef => ProjectRef.fromUrl(tripId);

  @override
  State<PolarstepsImportScreen> createState() =>
      _PolarstepsImportScreenState();
}

class _PolarstepsImportScreenState
    extends State<PolarstepsImportScreen> {
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final n = context.read<PolarstepsImportNotifier>();
      n.projectRef = widget.projectRef;
      n.loadTrips();
    });
  }

  Future<void> _import() async {
    final notifier = context.read<PolarstepsImportNotifier>();
    final projectNotifier = context.read<ProjectNotifier>();
    await notifier.importSelected(widget.projectRef);
    if (!notifier.hasRunResult) return; // refused to start: [error] says why
    await _afterRun(notifier, projectNotifier);
  }

  /// "Complete the import" (#716, Decision 7): never started on its own.
  Future<void> _complete() async {
    final notifier = context.read<PolarstepsImportNotifier>();
    final projectNotifier = context.read<ProjectNotifier>();
    // A failed reload started nothing; the card says so and keeps the action.
    if (!await notifier.completeImport(widget.projectRef)) return;
    await _afterRun(notifier, projectNotifier);
  }

  /// After a run (#716, Decision 6): reload the trip, wait while photos are
  /// still being fetched, then either leave on a clean run or stay with the
  /// result in words, and open the upgrade sheet (or the owner dialog) once.
  Future<void> _afterRun(PolarstepsImportNotifier notifier,
      ProjectNotifier projectNotifier) async {
    final projectRef = widget.projectRef;
    // For a screen with a trip notifier of its own (the view screen), and
    // whether or not this screen is still open (#730).
    if (notifier.runChangedTrip) tripImportSignal.finished(projectRef);
    // Off this screen, only while the app still has this trip open, as for a
    // re-sync (I2-1): the notifier is app-wide.
    if (notifier.runChangedTrip &&
        (mounted || projectNotifier.ref == projectRef)) {
      // Reload the project so the newly-added memories appear immediately
      // in the activity panel and on the map when we pop back to AppScreen —
      // with the notifier's ref when it holds this trip, so a known owner
      // and role are not reset to unknown (#681 D9b, R2-3).
      projectNotifier.load(projectRef.orKnown(projectNotifier.ref));
      projectNotifier.startPhotoPolling(projectRef);
    }
    if (!mounted) return;

    await notifier.waitForPhotos(projectRef);
    // "Close", or the screen left: the fetches go on, nothing more to say.
    if (!mounted || notifier.waitCancelled) return;

    final added = notifier.lastRunAdded;
    final queued = notifier.photosQueued;
    if (_isCleanRun(notifier)) {
      final done = added > 0
          ? '$added ${added == 1 ? 'memory' : 'memories'} added'
          // A completion may only have re-synced photos.
          : queued > 0
              ? '$queued ${queued == 1 ? 'photo' : 'photos'} queued'
              : null;
      final text = done == null
          ? 'No steps were imported'
          : notifier.photosStillFetching
              ? '$done. $kPhotosStillFetching'
              : done;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(text)));
      if (done != null) context.pop();
      return;
    }

    // One sheet per run: from the refusal the run met, else from the one
    // that left photos out in the background.
    final quota = notifier.takeQuotaError() ?? notifier.fetchSummary?.quota;
    if (quota != null) {
      await showUpgradeSheet(context, quota);
      // The account may have room now: the action and the words follow.
      if (mounted) await notifier.refreshFetchSummary(projectRef);
    }
  }

  /// Nothing was kept out: every selected step was imported and no photo was
  /// left out or failed to queue.
  bool _isCleanRun(PolarstepsImportNotifier n) =>
      n.failedSteps.isEmpty &&
      n.stepsNotStarted == 0 &&
      n.stepsWithMissingPhotos == 0 &&
      n.limitRefusal == null &&
      _photosLeftOut(n) == 0;

  /// Re-sync (or, after a confirmation, replace) the photos of an imported
  /// [step] (#565), then reload the trip and poll for the downloads as the
  /// import does.
  Future<void> _resync(Map<String, dynamic> step,
      {required bool replace}) async {
    final notifier = context.read<PolarstepsImportNotifier>();
    // Read before any await: the trip must still reload and poll if the user
    // leaves this screen mid-run with the trip still open, and the app-wide
    // ProjectNotifier outlives it — otherwise a replace leaves its deleted
    // photos on screen.
    final projectNotifier = context.read<ProjectNotifier>();
    final projectRef = widget.projectRef;
    if (replace) {
      final name = (step['name'] as String?)?.isNotEmpty == true
          ? step['name'] as String
          : 'this step';
      final count = _photoLinkCount(step);
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Replace all photos?'),
          content: Text(
              'Every photo of the memory "$name" is deleted first, including '
              'photos you added by hand and photos upgraded from another '
              'source. Then the step\'s $count '
              '${count == 1 ? 'photo is' : 'photos are'} downloaded again '
              'from Polarsteps.'),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(context).pop(false),
              child: const Text('Cancel'),
            ),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(true),
              child: const Text('Replace photos'),
            ),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
    }

    final outcome = await notifier.resyncStepPhotos(step, replace: replace);
    if (outcome.prepared) tripImportSignal.finished(projectRef);

    // Off this screen, only while the app still has this trip open: the
    // notifier is app-wide, and a load replaces whatever trip is open — the
    // user may have opened another one since (I2-1). No trip open, no reload.
    if (outcome.prepared && (mounted || projectNotifier.ref == projectRef)) {
      projectNotifier.load(projectRef.orKnown(projectNotifier.ref));
      projectNotifier.startPhotoPolling(projectRef);
    }
    if (!mounted) return;

    final queued = '${outcome.queued} '
        '${outcome.queued == 1 ? 'photo' : 'photos'} queued';
    final quota = outcome.quota;
    // A refused prepare call is said by the sheet alone (#716): its server
    // wording is written to the payer.
    if (outcome.prepared || quota == null) {
      final text = outcome.success
          ? queued
          : outcome.prepared
              ? '$queued, ${outcome.failed} failed'
              : outcome.message ?? 'Could not re-sync the photos';
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(text)),
      );
    }
    if (quota != null) await showUpgradeSheet(context, quota);
  }

  void _showFailureDetails(
      BuildContext context, List<ImportFailure> failures) {
    if (!context.mounted) return;
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Steps that failed'),
        content: SizedBox(
          width: double.maxFinite,
          child: ListView.separated(
            shrinkWrap: true,
            itemCount: failures.length,
            separatorBuilder: (_, _) => const Divider(height: 1),
            itemBuilder: (context, i) {
              final f = failures[i];
              return ListTile(
                title: Text(f.stepName),
                subtitle: Text(f.reason),
              );
            },
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('Close'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Consumer<PolarstepsImportNotifier>(
      builder: (context, notifier, _) {
        return Scaffold(
          appBar: AppBar(
            leading: BackButton(onPressed: () => context.pop()),
            title: Text(
              notifier.selectedTrip != null
                  ? notifier.selectedTrip!['name'] as String? ?? 'Steps'
                  : 'Import from Polarsteps',
            ),
            actions: [
              if (notifier.selectedTrip != null)
                TextButton(
                  onPressed: notifier.isImporting ||
                          notifier.isWaitingForPhotos ||
                          notifier.isCompleting
                      ? null
                      : notifier.clearTrip,
                  child: const Text('Change trip'),
                ),
            ],
          ),
          body: _buildBody(context, notifier),
          bottomNavigationBar: notifier.selectedTrip != null
              ? _buildBottomBar(context, notifier)
              : null,
        );
      },
    );
  }

  Widget _buildBody(
      BuildContext context, PolarstepsImportNotifier notifier) {
    if (notifier.tokenExpired) {
      return _ReconnectPanel(notifier: notifier);
    }

    if (notifier.polarstepsNotConnected) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.link_off, size: 48),
              const SizedBox(height: 16),
              const Text(
                'Polarsteps not connected',
                style: TextStyle(fontSize: 18),
              ),
              const SizedBox(height: 8),
              const Text(
                'Go to Settings to paste your Polarsteps token.',
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 16),
              OutlinedButton(
                onPressed: () => context.push('/settings'),
                child: const Text('Open Settings'),
              ),
            ],
          ),
        ),
      );
    }

    if (notifier.isLoadingTrips) {
      return const Center(child: CircularProgressIndicator());
    }

    if (notifier.error != null && notifier.selectedTrip == null) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Text(notifier.error!),
        ),
      );
    }

    // Phase 1: pick a trip
    if (notifier.selectedTrip == null) {
      return _TripList(notifier: notifier);
    }

    // Phase 2: step list, under the last run's result or the offer to
    // complete an earlier import (#716).
    final list = _StepList(notifier: notifier, onResync: _resync);
    if (notifier.isWaitingForPhotos ||
        notifier.isImporting ||
        (!notifier.hasRunResult &&
            !notifier.canCompleteImport &&
            notifier.completionError == null)) {
      return list;
    }
    return Column(
      children: [
        _ResultCard(
          notifier: notifier,
          onComplete: _complete,
          onDetails: () => _showFailureDetails(context, [
            for (final f in notifier.failedSteps)
              if (f.kind == ImportFailureKind.error) f,
          ]),
        ),
        Expanded(child: list),
      ],
    );
  }

  /// Waiting for the background photo fetches (#716): progress, and "Close",
  /// which leaves them running.
  Widget _buildWaitBar(
      BuildContext context, PolarstepsImportNotifier notifier) {
    final peak = notifier.photosPendingPeak;
    final pending = notifier.photosPending;
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            LinearProgressIndicator(
                value: peak > 0 ? (peak - pending) / peak : null),
            const SizedBox(height: 6),
            Text(
              pending > 0
                  ? 'Fetching photos: $pending still to fetch…'
                  : 'Checking the photos…',
              style: Theme.of(context).textTheme.bodySmall,
            ),
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              child: OutlinedButton(
                onPressed: () {
                  notifier.cancelWait();
                  context.pop();
                },
                child: const Text('Close'),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildBottomBar(
      BuildContext context, PolarstepsImportNotifier notifier) {
    if (notifier.isWaitingForPhotos) return _buildWaitBar(context, notifier);
    final count = notifier.selectedStepIds.length;
    final isImporting = notifier.isImporting || notifier.isCompleting;

    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (notifier.isCompleting && !notifier.isImporting) ...[
              const LinearProgressIndicator(),
              const SizedBox(height: 6),
              Text(
                'Completing the import…',
                style: Theme.of(context).textTheme.bodySmall,
              ),
              const SizedBox(height: 8),
            ] else if (isImporting) ...[
              LinearProgressIndicator(
                value: notifier.importTotal > 0
                    ? notifier.importedCount / notifier.importTotal
                    : null,
              ),
              const SizedBox(height: 6),
              Text(
                'Importing ${notifier.importedCount} / ${notifier.importTotal}…',
                style: Theme.of(context).textTheme.bodySmall,
              ),
              const SizedBox(height: 8),
            ],
            if (notifier.error != null) ...[
              Text(
                notifier.error!,
                style: TextStyle(
                    color: Theme.of(context).colorScheme.error, fontSize: 12),
                textAlign: TextAlign.center,
              ),
              const SizedBox(height: 8),
            ],
            SizedBox(
              width: double.infinity,
              child: FilledButton(
                onPressed: (count == 0 || isImporting) ? null : _import,
                child: isImporting
                    ? const SizedBox(
                        width: 20,
                        height: 20,
                        child: CircularProgressIndicator(
                            strokeWidth: 2, color: Colors.white),
                      )
                    : Text('Import $count ${count == 1 ? 'step' : 'steps'}'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ── Result of a run, and "Complete the import" (#716) ──────────────────────────

class _ResultCard extends StatelessWidget {
  final PolarstepsImportNotifier notifier;
  final VoidCallback onComplete;
  final VoidCallback onDetails;

  const _ResultCard({
    required this.notifier,
    required this.onComplete,
    required this.onDetails,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final n = notifier;
    final myId = api.tokenUserId;
    final List<String> lines;
    if (n.hasRunResult) {
      lines = importResultLines(n, myId: myId);
    } else {
      // A later visit: only what the server still holds as left out.
      final summary = n.fetchSummary;
      final quota = summary?.quota;
      lines = [
        if (summary != null && summary.leftOut > 0)
          photosLeftOutText(summary.leftOut, quota,
              own: quota?.isOwnAccount(myId) ?? true),
      ];
    }
    final hasErrors =
        n.failedSteps.any((f) => f.kind == ImportFailureKind.error);
    return Card(
      margin: const EdgeInsets.fromLTRB(12, 8, 12, 4),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(16, 12, 16, 4),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          mainAxisSize: MainAxisSize.min,
          children: [
            for (final line in lines)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Text(line, style: theme.textTheme.bodyMedium),
              ),
            if (n.completionError != null)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Text(
                  n.completionError!,
                  style: theme.textTheme.bodyMedium
                      ?.copyWith(color: theme.colorScheme.error),
                ),
              ),
            Wrap(
              alignment: WrapAlignment.end,
              spacing: 8,
              children: [
                if (hasErrors)
                  TextButton(
                    onPressed: onDetails,
                    child: const Text('Details'),
                  ),
                if (n.canCompleteImport)
                  FilledButton.tonal(
                    onPressed: onComplete,
                    child: const Text('Complete the import'),
                  ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}

// ── Reconnect panel (token expired) ─────────────────────────────────────────────

class _ReconnectPanel extends StatefulWidget {
  final PolarstepsImportNotifier notifier;

  const _ReconnectPanel({required this.notifier});

  @override
  State<_ReconnectPanel> createState() => _ReconnectPanelState();
}

class _ReconnectPanelState extends State<_ReconnectPanel> {
  final _tokenCtrl = TextEditingController();

  @override
  void dispose() {
    _tokenCtrl.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    await widget.notifier.reconnect(_tokenCtrl.text);
    // On success the notifier clears tokenExpired and resumes; this panel is
    // then replaced by the trip/step list. On failure it stays with an error.
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final n = widget.notifier;
    return Center(
      child: SingleChildScrollView(
        padding: const EdgeInsets.all(32),
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 420),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Icon(Icons.lock_clock_outlined,
                  size: 48, color: theme.colorScheme.primary),
              const SizedBox(height: 16),
              Text(
                'Your Polarsteps session expired',
                textAlign: TextAlign.center,
                style: theme.textTheme.titleMedium,
              ),
              const SizedBox(height: 8),
              Text(
                'Paste a fresh remember_token to reconnect — your selection is kept '
                'and the import continues right where it left off.',
                textAlign: TextAlign.center,
                style: theme.textTheme.bodySmall,
              ),
              const SizedBox(height: 8),
              Text(
                'In your browser: DevTools → Application → Cookies → polarsteps.com → '
                'copy the remember_token value.',
                textAlign: TextAlign.center,
                style: theme.textTheme.bodySmall?.copyWith(
                  color: theme.colorScheme.onSurfaceVariant,
                ),
              ),
              const SizedBox(height: 16),
              TextField(
                controller: _tokenCtrl,
                obscureText: true,
                enabled: !n.reconnecting,
                onSubmitted: (_) => n.reconnecting ? null : _submit(),
                decoration: const InputDecoration(
                  labelText: 'remember_token',
                  hintText: 'Paste cookie value here…',
                  border: OutlineInputBorder(),
                  isDense: true,
                ),
              ),
              if (n.error != null) ...[
                const SizedBox(height: 8),
                Text(
                  n.error!,
                  textAlign: TextAlign.center,
                  style: TextStyle(
                      color: theme.colorScheme.error, fontSize: 12),
                ),
              ],
              const SizedBox(height: 16),
              FilledButton(
                onPressed: n.reconnecting ? null : _submit,
                child: n.reconnecting
                    ? const SizedBox(
                        width: 18,
                        height: 18,
                        child: CircularProgressIndicator(
                            strokeWidth: 2, color: Colors.white),
                      )
                    : const Text('Reconnect & resume'),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

// ── Trip list (phase 1) ────────────────────────────────────────────────────────

class _TripList extends StatelessWidget {
  final PolarstepsImportNotifier notifier;

  const _TripList({required this.notifier});

  @override
  Widget build(BuildContext context) {
    if (notifier.trips.isEmpty) {
      return const Center(child: Text('No trips found'));
    }
    return ListView.separated(
      padding: const EdgeInsets.symmetric(vertical: 8),
      itemCount: notifier.trips.length,
      separatorBuilder: (_, _) => const Divider(height: 1),
      itemBuilder: (context, i) {
        final trip = notifier.trips[i];
        final name = trip['name'] as String? ?? 'Trip ${i + 1}';
        final start = trip['start_date'] as String?;
        final end = trip['end_date'] as String?;
        final count = (trip['steps_count'] as int?) ?? 0;

        String subtitle = '';
        if (start != null) subtitle = start;
        if (end != null && end != start) subtitle += ' – $end';
        if (count > 0) {
          subtitle +=
              subtitle.isNotEmpty ? '  ·  $count steps' : '$count steps';
        }

        return ListTile(
          title: Text(name),
          subtitle: subtitle.isNotEmpty ? Text(subtitle) : null,
          trailing: const Icon(Icons.chevron_right),
          onTap: () => notifier.selectTrip(trip),
        );
      },
    );
  }
}

// ── Step list (phase 2) ────────────────────────────────────────────────────────

/// How many of [step]'s photos have a link to download from.
int _photoLinkCount(Map<String, dynamic> step) =>
    ((step['photos'] as List?)?.cast<Map<String, dynamic>>() ?? [])
        .where((p) => (p['url'] as String?)?.isNotEmpty == true)
        .length;

enum _ResyncAction { resync, replace }

class _StepList extends StatelessWidget {
  final PolarstepsImportNotifier notifier;
  final Future<void> Function(Map<String, dynamic> step,
      {required bool replace}) onResync;

  const _StepList({required this.notifier, required this.onResync});

  /// The trailing menu of an imported step that names its memory: "Re-sync
  /// photos", and for the trip's owner "Replace all photos…" (disabled when
  /// the step has no photo link). Progress replaces it while a run is going.
  Widget _resyncMenu(Map<String, dynamic> step, int? id) {
    if (id != null && notifier.resyncingStepIds.contains(id)) {
      return const Padding(
        padding: EdgeInsets.all(12),
        child: SizedBox(
          width: 24,
          height: 24,
          child: CircularProgressIndicator(strokeWidth: 2),
        ),
      );
    }
    return PopupMenuButton<_ResyncAction>(
      tooltip: 'Photo actions',
      enabled: !notifier.isImporting,
      onSelected: (action) =>
          onResync(step, replace: action == _ResyncAction.replace),
      itemBuilder: (_) => [
        const PopupMenuItem(
          value: _ResyncAction.resync,
          child: Text('Re-sync photos'),
        ),
        if (notifier.ownsTrip)
          PopupMenuItem(
            value: _ResyncAction.replace,
            enabled: _photoLinkCount(step) > 0,
            child: const Text('Replace all photos…'),
          ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    if (notifier.isLoadingSteps) {
      return const Center(child: CircularProgressIndicator());
    }

    if (notifier.steps.isEmpty) {
      return const Center(child: Text('No published steps found'));
    }

    final allSelected =
        notifier.selectedStepIds.length == notifier.steps.length;

    return Column(
      children: [
        // Select all / clear bar
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          child: Row(
            children: [
              Text(
                '${notifier.steps.length} steps',
                style: Theme.of(context).textTheme.bodySmall,
              ),
              const Spacer(),
              TextButton(
                onPressed: allSelected
                    ? notifier.clearSelection
                    : notifier.selectAll,
                child: Text(allSelected ? 'Clear' : 'Select all'),
              ),
            ],
          ),
        ),
        const Divider(height: 1),
        Expanded(
          child: ListView.separated(
            itemCount: notifier.steps.length,
            separatorBuilder: (_, _) => const Divider(height: 1),
            itemBuilder: (context, i) {
              final ri = notifier.steps.length - 1 - i;
              final step = notifier.steps[ri];
              final id = step['id'] as int?;
              final name =
                  (step['name'] as String?)?.isNotEmpty == true
                      ? step['name'] as String
                      : 'Step ${ri + 1}';
              final date = step['date'] as String?;
              final locationName = step['location_name'] as String?;
              final photos =
                  (step['photos'] as List?)?.cast<Map<String, dynamic>>() ??
                      [];
              final thumbUrl = photos.isNotEmpty
                  ? photos.first['thumb_url'] as String?
                  : null;
              final alreadyImported =
                  id != null && notifier.alreadyImportedIds.contains(id);
              final selected =
                  !alreadyImported && id != null && notifier.selectedStepIds.contains(id);

              final tile = CheckboxListTile(
                value: alreadyImported ? false : selected,
                onChanged: alreadyImported || id == null || notifier.isImporting
                    ? null
                    : (_) => notifier.toggleStep(id),
                title: Text(name, maxLines: 1, overflow: TextOverflow.ellipsis),
                subtitle: alreadyImported
                    ? Text(
                        'Already imported',
                        style: TextStyle(
                          color: Theme.of(context).colorScheme.outline,
                          fontSize: 12,
                        ),
                      )
                    : Text(
                        [
                          ?date,
                          ?locationName,
                          if (photos.isNotEmpty)
                            '${photos.length} photo${photos.length > 1 ? 's' : ''}',
                        ].join('  ·  '),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                      ),
                secondary: thumbUrl != null
                    ? ClipRRect(
                        borderRadius: BorderRadius.circular(4),
                        child: Image.network(
                          thumbUrl,
                          width: 48,
                          height: 48,
                          fit: BoxFit.cover,
                          errorBuilder: (_, _, _) =>
                              const SizedBox(width: 48, height: 48),
                        ),
                      )
                    : null,
              );
              if (!alreadyImported || step['memory_id'] == null) return tile;
              return Row(
                children: [
                  Expanded(child: tile),
                  _resyncMenu(step, id),
                ],
              );
            },
          ),
        ),
      ],
    );
  }
}
