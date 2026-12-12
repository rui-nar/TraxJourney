import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../api/client.dart';
import '../api/photo_fetch_api.dart';
import '../billing/billing_service.dart';
import '../core/project_ref.dart';
import '../crypto/encryption.dart';
import '../crypto/encryption_service.dart' show encryptionRefusalMessage;

/// Why a step was not imported, so the result can group the steps a plan
/// limit kept out under one line (#716, Decision 6).
enum ImportFailureKind {
  /// Any other failure; its reason is listed in "Details".
  error,

  /// Refused because the account is at a limit of its plan (`projects`,
  /// `storage`): the run stopped there.
  planLimit,

  /// Refused because the step falls outside the days the plan covers
  /// (`trip_days`): the run went on with the other steps.
  outsidePlanDays,
}

/// One step that failed to import, with the reason shown in the "Details"
/// list on the completion summary (see [PolarstepsImportNotifier.failedSteps]).
class ImportFailure {
  final String stepName;
  final String reason;
  final ImportFailureKind kind;
  const ImportFailure(this.stepName, this.reason,
      {this.kind = ImportFailureKind.error});
}

/// Whether a refusal ends an import run (#716, Decision 6): every limit but
/// the trip's length is about the account, so the next step would be refused
/// too. A `trip_days` refusal is about one step's date, and later steps inside
/// the covered span still fit — unless the trip is already longer than the
/// plan covers (#732): the server then refuses every addition to it, whatever
/// its date, and reports the trip's length as `used`.
bool endsImportRun(QuotaError quota) {
  if (quota.resource != 'trip_days') return true;
  final limit = quota.limit;
  return limit != null && quota.used > limit;
}

/// What a re-sync or replace of one imported step's photos came to
/// ([PolarstepsImportNotifier.resyncStepPhotos]).
class ResyncOutcome {
  /// The prepare call succeeded and the photos were queued. False when
  /// nothing was sent, or the server refused the prepare call.
  final bool success;

  /// The prepare call succeeded: the memory's photos may have changed, so the
  /// trip must be reloaded even if some posts failed.
  final bool prepared;

  /// Photos accepted by the server for download.
  final int queued;

  /// Photos whose post failed.
  final int failed;

  /// Of [failed], the posts a plan refused (#716).
  final int refused;

  /// Why it failed (server wording for a refusal); null on success. Null too
  /// for a plan refusal, which is in [quota] instead.
  final String? message;

  /// A plan refusal of the prepare call or of a photo post (#716): the caller
  /// opens the upgrade sheet for it rather than showing the server's words.
  final QuotaError? quota;

  const ResyncOutcome({
    required this.success,
    this.prepared = false,
    this.queued = 0,
    this.failed = 0,
    this.refused = 0,
    this.message,
    this.quota,
  });
}

/// Per-step outcome of [PolarstepsImportNotifier._importStep], used to build
/// the batch summary in [PolarstepsImportNotifier.importSelected].
typedef _StepOutcome = ({
  bool success,
  String stepName,
  String? failReason,
  ImportFailureKind failKind,
  int photosQueued,
  int photosRefused,
  int photosFailed,
});

/// What one photo post came to.
enum _PhotoPost { queued, refused, failed }

class PolarstepsImportNotifier extends ChangeNotifier {
  // Injectable so tests can supply an ApiClient backed by a MockClient.
  final ApiClient _api;

  PolarstepsImportNotifier({
    ApiClient? client,
    this.photoWaitInterval = const Duration(seconds: 3),
    this.photoWaitCeiling = const Duration(minutes: 5),
  }) : _api = client ?? api;

  /// How often [waitForPhotos] reads the fetch summary, and for how long at
  /// most (#716, Decision 6). Injectable for tests.
  final Duration photoWaitInterval;
  final Duration photoWaitCeiling;

  // ── Project context ────────────────────────────────────────────────────────
  ProjectRef? _projectRef;
  set projectRef(ProjectRef value) => _projectRef = value;

  // ── Trips ──────────────────────────────────────────────────────────────────
  List<Map<String, dynamic>> trips = [];
  Map<String, dynamic>? selectedTrip;
  bool isLoadingTrips = false;

  // ── Steps ──────────────────────────────────────────────────────────────────
  List<Map<String, dynamic>> steps = [];
  final Set<int> selectedStepIds = {};
  final Set<int> alreadyImportedIds = {};
  bool isLoadingSteps = false;

  /// Whether the signed-in user owns the selected trip, loaded once per trip
  /// selection; false when it cannot be determined. Gates "Replace all
  /// photos…", which the server allows to the trip's owner only.
  bool ownsTrip = false;

  /// Ids of the steps whose photos are being re-synced or replaced now: one
  /// run at a time per step.
  final Set<int> resyncingStepIds = {};

  // ── Import ─────────────────────────────────────────────────────────────────
  bool isImporting = false;
  int importedCount = 0;
  int importTotal = 0;

  /// Steps that failed to import in the last [importSelected] run, with why —
  /// so a partial-batch failure is attributable instead of only showing up as
  /// a lower success count. Cleared at the start of each run.
  final List<ImportFailure> failedSteps = [];

  /// Count of successfully-imported steps in the last run whose memory was
  /// created but at least one photo failed to upload. Cleared at the start
  /// of each run. A photo a plan refused is not a failure here: it is in
  /// [photosRefused], and the server keeps it as left out.
  int stepsWithMissingPhotos = 0;

  // ── Plan limits and the run's result (#716) ───────────────────────────────

  /// Whether a run (an import, or a completion) has finished on this screen
  /// since the Polarsteps trip was chosen: its result is then shown.
  bool hasRunResult = false;

  /// Memories the last run created.
  int lastRunAdded = 0;

  /// The plan refusal the last run met: the account-level one when there was
  /// one (it ended the run), else the first `trip_days` one. Kept for the
  /// result's wording; [takeQuotaError] hands it out once for the sheet.
  QuotaError? limitRefusal;
  bool _refusalTaken = false;

  /// The last run stopped at an account-level refusal: nothing further was
  /// started.
  bool stoppedAtLimit = false;

  /// Selected steps the last run never started, because it had stopped. They
  /// stay selected and have no entry in [failedSteps].
  int stepsNotStarted = 0;

  /// Photo posts of the last run a plan refused. The server records them as
  /// left out; this count stands in for its summary on an older server.
  int photosRefused = 0;

  /// Photo posts the server accepted in the last run (imports and re-syncs).
  int photosQueued = 0;

  /// The last run changed the trip: a memory was created or a re-sync
  /// prepared one. The trip is then reloaded.
  bool runChangedTrip = false;

  /// The refusal for the upgrade sheet, once per run: null after the first
  /// call, until the next run.
  QuotaError? takeQuotaError() {
    if (_refusalTaken) return null;
    _refusalTaken = true;
    return limitRefusal;
  }

  // ── Waiting for the background photo fetches (#716) ───────────────────────

  /// [waitForPhotos] is reading the fetch summary until nothing is pending.
  bool isWaitingForPhotos = false;

  /// Photos still being fetched, as last read; and the most seen during this
  /// wait, for the progress bar.
  int photosPending = 0;
  int photosPendingPeak = 0;

  /// The wait ended at its ceiling with photos still pending.
  bool photosStillFetching = false;

  /// The trip's last fetch summary: after a run, or read when the Polarsteps
  /// trip was chosen. Null when none could be read.
  PhotoFetchSummary? fetchSummary;

  /// The server has no fetch summary (404: an older one). The result then
  /// says only what the run itself saw.
  bool fetchSummaryUnavailable = false;

  /// The user closed the wait ("Close"): the fetches go on without it.
  bool waitCancelled = false;
  Timer? _waitTimer;
  Completer<void>? _waitTick;

  // ── Completing the import (#716, Decision 7) ──────────────────────────────

  /// [completeImport] is reloading the steps or re-syncing photos.
  bool isCompleting = false;

  /// Why the last completion could not start (the steps reload failed).
  String? completionError;

  /// An import of the chosen Polarsteps trip has run on this screen. Only
  /// then is the selection of steps not yet imported the user's choice, which
  /// [completeImport] carries on with; before, it is the pre-selection of
  /// every new step (I1-1).
  bool _importRanHere = false;

  /// "Complete the import" is offered: the trip has photos left out, or the
  /// last run left selected steps out. Never while something runs.
  bool get canCompleteImport {
    if (selectedTrip == null ||
        isImporting ||
        isWaitingForPhotos ||
        isCompleting) {
      return false;
    }
    final leftOut = fetchSummary?.leftOut ?? 0;
    return leftOut > 0 ||
        (hasRunResult && (failedSteps.isNotEmpty || stepsNotStarted > 0));
  }

  String? error;
  bool polarstepsNotConnected = false;

  // ── Token expiry / reconnect ─────────────────────────────────────────────────
  /// True when a Polarsteps call failed because the remember_token expired.
  /// The screen shows an inline reconnect panel instead of a raw error.
  bool tokenExpired = false;

  /// True while a reconnect (+ resume) is in flight.
  bool reconnecting = false;

  /// The operation to re-run after a successful reconnect (the call that hit
  /// the 401), so the user resumes exactly where they were.
  Future<void> Function()? _resumeAction;

  /// A 401 from a Polarsteps endpoint (detail contains "polarsteps"), as
  /// opposed to an app-JWT 401 (detail "Token expired"/"Invalid token") which
  /// must NOT be treated as a Polarsteps reconnect.
  bool _isPolarstepsAuth(ApiException e) =>
      e.statusCode == 401 && e.body.toLowerCase().contains('polarsteps');

  // ── Load trips ─────────────────────────────────────────────────────────────

  Future<void> loadTrips() async {
    isLoadingTrips = true;
    error = null;
    polarstepsNotConnected = false;
    notifyListeners();
    try {
      final raw =
          await _api.get('/api/polarsteps/trips') as List<dynamic>;
      trips = raw.cast<Map<String, dynamic>>();
    } on ApiException catch (e) {
      if (_isPolarstepsAuth(e)) {
        tokenExpired = true;
        _resumeAction = loadTrips;
      } else if (e.statusCode == 400 &&
          e.body.toLowerCase().contains('not connected')) {
        polarstepsNotConnected = true;
      } else {
        error = e.toString().replaceFirst('Exception: ', '');
      }
    } on Exception catch (e) {
      error = e.toString().replaceFirst('Exception: ', '');
    } finally {
      isLoadingTrips = false;
      notifyListeners();
    }
  }

  // ── Select trip → load steps ───────────────────────────────────────────────

  Future<void> selectTrip(Map<String, dynamic> trip) async {
    selectedTrip = trip;
    steps = [];
    selectedStepIds.clear();
    alreadyImportedIds.clear();
    ownsTrip = false;
    isLoadingSteps = true;
    error = null;
    _importRanHere = false;
    _resetRunResult();
    fetchSummary = null;
    fetchSummaryUnavailable = false;
    notifyListeners();
    try {
      _applySteps(await _fetchSteps(trip));

      // Pre-select only new (not yet imported) steps
      for (final s in steps) {
        final id = s['id'];
        if (id is int && !alreadyImportedIds.contains(id)) {
          selectedStepIds.add(id);
        }
      }

      final ref = _projectRef;
      // Who may replace photos; an unknown owner reads as "not the owner".
      if (ref != null) {
        try {
          ownsTrip = await _ownsTrip(ref);
        } on Exception {
          ownsTrip = false;
        }
        // Photos an earlier import left out: "Complete the import" is offered
        // on this later visit too (#716, Decision 7).
        await _readFetchSummary(ref);
      }
    } on ApiException catch (e) {
      if (_isPolarstepsAuth(e)) {
        // Keep selectedTrip so the reconnect resumes by reloading these steps.
        tokenExpired = true;
        _resumeAction = () => selectTrip(trip);
      } else {
        error = e.toString().replaceFirst('Exception: ', '');
      }
    } on Exception catch (e) {
      error = e.toString().replaceFirst('Exception: ', '');
    } finally {
      isLoadingSteps = false;
      notifyListeners();
    }
  }

  void clearTrip() {
    selectedTrip = null;
    steps = [];
    selectedStepIds.clear();
    alreadyImportedIds.clear();
    ownsTrip = false;
    _importRanHere = false;
    _resetRunResult();
    fetchSummary = null;
    fetchSummaryUnavailable = false;
    notifyListeners();
  }

  /// The steps listing for [trip], which names the memory each imported step
  /// became (`memory_id`) when this screen has a trip. Throws on failure.
  Future<List<Map<String, dynamic>>> _fetchSteps(
      Map<String, dynamic> trip) async {
    final tripId = trip['id'] as int;
    final ref = _projectRef;
    final projectParam =
        ref != null ? '?for_trip=${Uri.encodeComponent(ref.id)}' : '';
    final raw = await _api
        .get('/api/polarsteps/trips/$tripId/steps$projectParam') as List<dynamic>;
    return raw.cast<Map<String, dynamic>>();
  }

  /// Take [fresh] as the steps, and which of them are already imported. The
  /// selection is the caller's.
  void _applySteps(List<Map<String, dynamic>> fresh) {
    steps = fresh;
    alreadyImportedIds.clear();
    for (final s in steps) {
      if (s['already_imported'] == true) {
        final id = s['id'];
        if (id is int) alreadyImportedIds.add(id);
      }
    }
  }

  /// Read [ref]'s fetch summary into [fetchSummary]. A 404 (older server)
  /// marks it unavailable; any other failure keeps what was there. Never
  /// throws: the summary is information.
  Future<PhotoFetchSummary?> _readFetchSummary(ProjectRef ref) async {
    try {
      final summary = await fetchPhotoFetchSummary(_api, ref);
      if (summary == null) {
        fetchSummaryUnavailable = true;
        fetchSummary = null;
      } else {
        fetchSummaryUnavailable = false;
        fetchSummary = summary;
      }
      return summary;
    } catch (_) {
      return null;
    }
  }

  // ── Reconnect after token expiry ─────────────────────────────────────────────

  /// Re-validate a freshly pasted remember_token, then resume the call that
  /// hit the 401. Returns true on success. On failure (invalid token), keeps
  /// the reconnect panel up and surfaces [error].
  Future<bool> reconnect(String token) async {
    final trimmed = token.trim();
    if (trimmed.isEmpty) return false;
    reconnecting = true;
    error = null;
    notifyListeners();
    try {
      await _api.post('/api/polarsteps/connect', {'remember_token': trimmed});
    } on ApiException catch (e) {
      error = apiErrorDetail(e.body);
      reconnecting = false;
      notifyListeners();
      return false;
    } on Exception catch (e) {
      error = e.toString().replaceFirst('Exception: ', '');
      reconnecting = false;
      notifyListeners();
      return false;
    }

    // Token accepted — drop the expired state and resume where we left off.
    tokenExpired = false;
    final resume = _resumeAction;
    _resumeAction = null;
    notifyListeners();
    if (resume != null) await resume();
    reconnecting = false;
    notifyListeners();
    return true;
  }

  // ── Selection ──────────────────────────────────────────────────────────────

  void toggleStep(int id) {
    if (selectedStepIds.contains(id)) {
      selectedStepIds.remove(id);
    } else {
      selectedStepIds.add(id);
    }
    notifyListeners();
  }

  void selectAll() {
    for (final s in steps) {
      final id = s['id'];
      if (id is int && !alreadyImportedIds.contains(id)) selectedStepIds.add(id);
    }
    notifyListeners();
  }

  void clearSelection() {
    selectedStepIds.clear();
    notifyListeners();
  }

  // ── Import ─────────────────────────────────────────────────────────────────

  /// Import selected steps as memories into [ref]'s project.
  ///
  /// For each step: POST /api/memories/ then upload each photo.
  /// Returns the count of successfully created memories.
  /// Memory text is encrypted when the user owns the trip and the account is
  /// encrypted (#505); while the key is locked, it refuses to start (#506).
  ///
  /// A plan refusal (#716, Decision 6): one about the account — on a memory
  /// or on a photo — ends the run: no further batch starts, and the batch in
  /// flight finishes, photos included, so that the server records each
  /// refused photo as left out. A `trip_days` refusal marks its step and the
  /// run goes on. Either way the refusal is kept in [limitRefusal], not
  /// [error].
  Future<int> importSelected(ProjectRef ref) async {
    _resetRunResult();
    return _importSelected(ref);
  }

  /// [importSelected] without resetting the run's result, so that a
  /// completion's re-syncs and its import are one run.
  Future<int> _importSelected(ProjectRef ref) async {
    final toImport = steps
        .where((s) => selectedStepIds.contains(s['id'] as int?))
        .toList();
    if (toImport.isEmpty) return 0;

    // Who owns the trip comes from the server (#681 D9b): the screen's ref may
    // be built from the URL, which carries no owner.
    final bool owned;
    try {
      owned = await _ownsTrip(ref);
    } on Exception catch (e) {
      error = _readableReason(e);
      notifyListeners();
      return 0;
    }
    final blocked = owned ? encryption.writeBlockedMessage : null;
    if (blocked != null) {
      error = blocked;
      notifyListeners();
      return 0;
    }

    isImporting = true;
    _importRanHere = true;
    importedCount = 0;
    importTotal = toImport.length;
    error = null;
    notifyListeners();

    int created = 0;
    const batchSize = 8;

    try {
      for (int start = 0; start < toImport.length; start += batchSize) {
        if (stoppedAtLimit) {
          stepsNotStarted += toImport.length - start;
          break;
        }
        final batch = toImport.sublist(
          start,
          (start + batchSize).clamp(0, toImport.length),
        );

        final results = await Future.wait(
          batch.map((step) => _importStep(step, ref, owned: owned)),
        );

        for (final outcome in results) {
          photosQueued += outcome.photosQueued;
          photosRefused += outcome.photosRefused;
          if (outcome.success) {
            created++;
            if (outcome.photosFailed > 0) stepsWithMissingPhotos++;
          } else {
            failedSteps.add(ImportFailure(
              outcome.stepName,
              outcome.failReason ?? 'Unknown error',
              kind: outcome.failKind,
            ));
          }
        }
        importedCount += batch.length;
        notifyListeners();
      }
    } finally {
      lastRunAdded += created;
      if (created > 0) runChangedTrip = true;
      hasRunResult = true;
      isImporting = false;
      notifyListeners();
    }
    return created;
  }

  /// Forget the last run's result, before a new run.
  void _resetRunResult() {
    hasRunResult = false;
    lastRunAdded = 0;
    failedSteps.clear();
    stepsWithMissingPhotos = 0;
    limitRefusal = null;
    _refusalTaken = false;
    stoppedAtLimit = false;
    stepsNotStarted = 0;
    photosRefused = 0;
    photosQueued = 0;
    runChangedTrip = false;
    photosStillFetching = false;
    waitCancelled = false;
    completionError = null;
  }

  /// Keep [quota], a refusal met during the run. An account-level one ends
  /// the run and wins over a `trip_days` one; of each kind, the first is kept.
  /// True when it ends the run.
  bool _recordRefusal(QuotaError quota) {
    if (endsImportRun(quota)) {
      if (!stoppedAtLimit) {
        stoppedAtLimit = true;
        limitRefusal = quota;
      }
      return true;
    }
    limitRefusal ??= quota;
    return false;
  }

  /// A failure in words, never the exception's own text (#716): what the
  /// encryption layer or the server said, else a sentence of ours.
  String _readableReason(Object e) {
    if (e is ApiException) {
      return encryptionRefusalMessage(e.statusCode, e.body) ??
          apiErrorReason(e) ??
          'The server could not do it (error ${e.statusCode}).';
    }
    if (e is TimeoutException) return 'The server took too long to answer.';
    final text = e.toString();
    // An Exception('…') of ours carries a sentence; anything else does not.
    if (e is Exception && text.startsWith('Exception: ')) {
      return text.substring('Exception: '.length);
    }
    return 'The server could not be reached.';
  }

  Future<_StepOutcome> _importStep(
    Map<String, dynamic> step,
    ProjectRef ref, {
    required bool owned,
  }) async {
    final stepName = (step['name'] as String?)?.isNotEmpty == true
        ? step['name'] as String
        : 'Step ${step['id'] ?? '?'}';

    final date = step['date'] as String?;
    if (date == null) {
      return (
        success: false,
        stepName: stepName,
        failReason: 'Missing date',
        failKind: ImportFailureKind.error,
        photosQueued: 0,
        photosRefused: 0,
        photosFailed: 0,
      );
    }

    final name = (step['name'] as String?)?.isNotEmpty == true
        ? step['name'] as String
        : null;
    final description = step['description'] as String?;
    final lat = (step['lat'] as num?)?.toDouble();
    final lon = (step['lon'] as num?)?.toDouble();
    final stepId = step['id'] as int?;

    try {
      // The trip owner's key encrypts memories; on another's trip they stay
      // plaintext (#505).
      final encName = owned ? await encryption.protect(name) : name;
      final encDescription =
          owned ? await encryption.protect(description) : description;
      final body = <String, dynamic>{
        'trip_id': ref.id,
        'date': date,
        'geo_mode': (lat != null && lon != null) ? 'custom' : 'start_of_day',
        'name': ?encName,
        'description': ?encDescription,
        'lat': ?lat,
        'lon': ?lon,
        'polarsteps_step_id': ?stepId,
      };
      final result = await _postWithRetry('/api/memories/', body);
      final memId = result['id']?.toString();
      var posts = const <_PhotoPost>[];
      if (memId != null) {
        // Photo uploads return 202 immediately (background download on server).
        // Fire all in parallel — no need to await sequentially. Each photo's
        // index in the step is sent as its `order`, so the server can place
        // it correctly even when downloads complete out of order. A failed
        // upload no longer vanishes silently — it's counted so the summary
        // can flag "some photos missing" for this step.
        final photos =
            (step['photos'] as List?)?.cast<Map<String, dynamic>>() ?? [];
        final toUpload = [
          for (final entry in photos.asMap().entries)
            if ((entry.value['url'] as String?)?.isNotEmpty == true) entry
        ];
        posts = await Future.wait([
          for (final entry in toUpload)
            _postPhoto(memId, entry.value['url'] as String, entry.key),
        ]);
      }
      return (
        success: true,
        stepName: stepName,
        failReason: null,
        failKind: ImportFailureKind.error,
        photosQueued: posts.where((p) => p == _PhotoPost.queued).length,
        photosRefused: posts.where((p) => p == _PhotoPost.refused).length,
        photosFailed: posts.where((p) => p == _PhotoPost.failed).length,
      );
    } on Exception catch (e) {
      final quota =
          e is ApiException ? QuotaError.fromApiException(e) : null;
      final ImportFailureKind kind;
      final String reason;
      if (quota == null) {
        kind = ImportFailureKind.error;
        reason = _readableReason(e);
      } else if (_recordRefusal(quota)) {
        kind = ImportFailureKind.planLimit;
        reason = 'Not imported: a plan limit was reached.';
      } else {
        kind = ImportFailureKind.outsidePlanDays;
        reason = 'Outside the days the plan covers.';
      }
      return (
        success: false,
        stepName: stepName,
        failReason: reason,
        failKind: kind,
        photosQueued: 0,
        photosRefused: 0,
        photosFailed: 0,
      );
    }
  }

  /// Post one photo; a plan refusal is recorded for the run (#716).
  Future<_PhotoPost> _postPhoto(String memId, String photoUrl, int order,
      {bool rerank = false, void Function(QuotaError)? onRefused}) async {
    try {
      await _uploadPhotoFromUrl(memId, photoUrl, order, rerank: rerank);
      return _PhotoPost.queued;
    } catch (e) {
      final quota =
          e is ApiException ? QuotaError.fromApiException(e) : null;
      if (quota == null) return _PhotoPost.failed;
      if (onRefused != null) {
        onRefused(quota);
      } else {
        _recordRefusal(quota);
      }
      return _PhotoPost.refused;
    }
  }

  Future<void> _uploadPhotoFromUrl(String memId, String photoUrl, int order,
      {bool rerank = false}) async {
    await _api.post(
      '/api/memories/$memId/photos/from-url',
      {'url': photoUrl, 'order': order, if (rerank) 'rerank': true},
    );
  }

  // ── Re-sync / replace an imported step's photos (#565) ─────────────────────

  /// Bring the photos of an already-imported [step]'s memory back in line with
  /// the step. [replace] false adds the photos the memory lacks and puts the
  /// ones it has back in the step's order; true deletes every photo of the
  /// memory first. The server prepares the memory in one call, then the
  /// step's photos are queued as the import queues them.
  ///
  /// The step names its memory in `memory_id` (steps listing); without it
  /// nothing is sent.
  Future<ResyncOutcome> resyncStepPhotos(Map<String, dynamic> step,
      {required bool replace}) async {
    final memId = step['memory_id']?.toString();
    if (memId == null || memId.isEmpty) {
      return const ResyncOutcome(
          success: false, message: 'This step has no memory to re-sync.');
    }
    final stepId = step['id'] as int?;
    if (stepId != null && !resyncingStepIds.add(stepId)) {
      return const ResyncOutcome(
          success: false,
          message: 'This step is already being re-synced.');
    }
    notifyListeners();

    try {
      final photos =
          (step['photos'] as List?)?.cast<Map<String, dynamic>>() ?? [];
      final toQueue = [
        for (final entry in photos.asMap().entries)
          if ((entry.value['url'] as String?)?.isNotEmpty == true) entry
      ];

      try {
        await _api.post('/api/memories/$memId/photos/resync', {
          'mode': replace ? 'replace' : 'merge',
          if (replace) 'photo_count': toQueue.length,
        });
      } on ApiException catch (e) {
        if (_isPolarstepsAuth(e)) {
          tokenExpired = true;
          _resumeAction = () async {
            await resyncStepPhotos(step, replace: replace);
          };
          return const ResyncOutcome(
              success: false, message: 'Your Polarsteps session expired.');
        }
        // A plan refusal is the caller's to turn into the sheet (#716): its
        // `detail` is written to the payer, who may not be this user.
        final quota = QuotaError.fromApiException(e);
        if (quota != null) {
          return ResyncOutcome(success: false, quota: quota);
        }
        return ResyncOutcome(success: false, message: apiErrorDetail(e.body));
      } on Exception catch (e) {
        return ResyncOutcome(success: false, message: _readableReason(e));
      }

      QuotaError? refusal;
      final results = await Future.wait([
        for (final entry in toQueue)
          _postPhoto(memId, entry.value['url'] as String, entry.key,
              rerank: !replace, onRefused: (q) => refusal ??= q),
      ]);
      final queued = results.where((p) => p == _PhotoPost.queued).length;
      final failed = results.length - queued;
      return ResyncOutcome(
        success: failed == 0,
        prepared: true,
        queued: queued,
        failed: failed,
        refused: results.where((p) => p == _PhotoPost.refused).length,
        message: failed == 0 ? null : '$failed could not be queued',
        quota: refusal,
      );
    } finally {
      if (stepId != null) resyncingStepIds.remove(stepId);
      notifyListeners();
    }
  }

  // ── Waiting for the photos (#716, Decision 6) ──────────────────────────────

  /// Read [ref]'s fetch summary every [photoWaitInterval] while photos are
  /// `pending`, for up to [photoWaitCeiling]; then [fetchSummary] holds what
  /// was left out. Still pending at the ceiling → [photosStillFetching]. A
  /// 404 (older server) ends the wait at once with [fetchSummaryUnavailable].
  /// [cancelWait] ends it early; the fetches go on on the server either way.
  Future<void> waitForPhotos(ProjectRef ref) async {
    isWaitingForPhotos = true;
    photosStillFetching = false;
    photosPending = 0;
    photosPendingPeak = 0;
    waitCancelled = false;
    notifyListeners();
    final waits = math.max(
        1, photoWaitCeiling.inMicroseconds ~/ photoWaitInterval.inMicroseconds);
    try {
      for (var waited = 0;; waited++) {
        final summary = await _readFetchSummary(ref);
        if (waitCancelled || _isDisposed) return;
        if (fetchSummaryUnavailable) return;
        if (summary != null) {
          photosPending = summary.pending;
          photosPendingPeak = math.max(photosPendingPeak, summary.pending);
          notifyListeners();
          if (summary.pending == 0) return;
        }
        // A read that failed keeps waiting on the last known count.
        if (waited >= waits) {
          photosStillFetching = (fetchSummary?.pending ?? 0) > 0;
          return;
        }
        if (!await _sleep(photoWaitInterval)) return;
      }
    } finally {
      _waitTimer = null;
      _waitTick = null;
      isWaitingForPhotos = false;
      notifyListeners();
    }
  }

  /// Read [ref]'s fetch summary again — after the upgrade sheet, say — so the
  /// result and "Complete the import" follow what the server holds now.
  Future<void> refreshFetchSummary(ProjectRef ref) async {
    await _readFetchSummary(ref);
    notifyListeners();
  }

  /// Wait [d]; false when [cancelWait] came first.
  Future<bool> _sleep(Duration d) async {
    final tick = Completer<void>();
    _waitTick = tick;
    _waitTimer = Timer(d, () {
      if (!tick.isCompleted) tick.complete();
    });
    await tick.future;
    return !waitCancelled && !_isDisposed;
  }

  /// Stop waiting for the photos ("Close"). The server keeps fetching them.
  void cancelWait() {
    waitCancelled = true;
    _waitTimer?.cancel();
    final tick = _waitTick;
    if (tick != null && !tick.isCompleted) tick.complete();
  }

  // ── Complete the import (#716, Decision 7) ─────────────────────────────────

  /// Bring in what a plan left out, as one run: reload the steps listing —
  /// it names the memory each imported step became — keeping the user's
  /// selection; re-sync (merge), one after the other, the steps whose memory
  /// has photos left out; then, when an import ran on this screen, import the
  /// selected steps not yet imported — those the run failed or never started.
  /// Both are idempotent: the server dedupes memories by step id and photos
  /// by content.
  ///
  /// On a screen where no import ran, the selection is only the
  /// pre-selection of every new step, not a choice: the completion then
  /// re-syncs and creates no memory, and the selection stays for the import
  /// button (I1-1).
  ///
  /// False when the reload failed: nothing was started, [completionError]
  /// says so, and the action stays offered.
  Future<bool> completeImport(ProjectRef ref) async {
    final trip = selectedTrip;
    if (trip == null) return false;
    final keep = Set.of(selectedStepIds);
    isCompleting = true;
    completionError = null;
    notifyListeners();
    try {
      try {
        _applySteps(await _fetchSteps(trip));
      } catch (e) {
        if (e is ApiException && _isPolarstepsAuth(e)) tokenExpired = true;
        completionError = 'The steps could not be reloaded from Polarsteps, '
            'so nothing was started. Try again.';
        return false;
      }
      // The selection the user had, minus what is imported now: a step they
      // had deselected stays out.
      selectedStepIds
        ..clear()
        ..addAll(keep.where((id) => !alreadyImportedIds.contains(id)));

      _resetRunResult();
      await _readFetchSummary(ref);
      final leftOut = fetchSummary?.memoriesWithLeftOut.toSet() ?? const {};
      for (final step in steps) {
        if (stoppedAtLimit) break;
        final memId = step['memory_id']?.toString();
        if (memId == null || !leftOut.contains(memId)) continue;
        final outcome = await resyncStepPhotos(step, replace: false);
        if (outcome.prepared) runChangedTrip = true;
        photosQueued += outcome.queued;
        final quota = outcome.quota;
        if (quota != null) {
          _recordRefusal(quota);
          photosRefused += outcome.refused;
        }
      }
      // Counts the steps it never starts when the re-syncs met a limit.
      if (_importRanHere) await _importSelected(ref);
      hasRunResult = true;
      return true;
    } finally {
      isCompleting = false;
      notifyListeners();
    }
  }

  /// Whether the signed-in user owns [ref]'s trip, as the server says (#681
  /// D9b): the ref's owner when it is known, else the trip's `/meta`
  /// `owner_id`. Throws when neither can say — the import then fails; it
  /// never guesses "owner", since ownership picks the key memories go under.
  Future<bool> _ownsTrip(ProjectRef ref) async {
    var ownerId = ref.ownerId;
    if (ownerId == null) {
      final meta = await _api.get(ref.path('/meta')) as Map<String, dynamic>;
      ownerId = meta['owner_id'] as int?;
    }
    final self = _api.tokenUserId;
    if (ownerId == null || self == null) {
      throw Exception('Could not check who owns this trip');
    }
    return ownerId == self;
  }

  /// POST with automatic retry on 5xx — handles transient server errors
  /// (DB startup race, SQLite lock contention, temporary overload).
  Future<Map<String, dynamic>> _postWithRetry(
    String url,
    Map<String, dynamic> body, {
    int maxAttempts = 3,
  }) async {
    for (int attempt = 0; attempt < maxAttempts; attempt++) {
      try {
        return await _api.post(url, body) as Map<String, dynamic>;
      } on ApiException catch (e) {
        if (e.statusCode >= 500 && attempt < maxAttempts - 1) {
          await Future.delayed(Duration(milliseconds: 600 * (attempt + 1)));
          continue;
        }
        rethrow;
      }
    }
    throw StateError('unreachable');
  }

  bool _isDisposed = false;

  /// A no-op once disposed. The route provides this notifier with the screen,
  /// so leaving the screen disposes it while a run is still in flight; that
  /// run's later notify would throw in debug builds and replace its result —
  /// a re-sync would then never reload the trip (#565, I2-2).
  @override
  void notifyListeners() {
    if (_isDisposed) return;
    super.notifyListeners();
  }

  @override
  void dispose() {
    _isDisposed = true;
    // Leaving the screen stops the wait, never the fetches.
    cancelWait();
    super.dispose();
  }
}
