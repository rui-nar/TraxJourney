/// Request flow for a trip video (docs/plans/TRIP_VIDEO_PLAN.md, U7): plan, the
/// consent step for encrypted trips (D2), then the job.
///
/// [VideoRequestNotifier] is a plain [ChangeNotifier] so the flow is
/// testable without a widget tree; `video_config_dialog.dart` renders it and
/// asks for consent when [VideoRequestPhase.consentNeeded] comes up.
///
/// Consent geometry is built here, on the device, from the activities
/// `ProjectNotifier` already decrypted (see its `_revealActivities`), each
/// track `/meta` deferred fetched and decrypted here. It is held only in
/// memory for this one request and sent only after
/// [VideoRequestNotifier.acceptConsent]; a declined request sends nothing.
/// A preview (docs/plans/VIDEO_PREVIEW_PLAN.md, D8) re-sends the same geometry, so
/// one consent covers the previews and the video of a dialog session.
///
/// Length, real-time pacing and "Selection only"
/// (docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, U6) go with every plan, create and
/// preview. A request carries geometry only for the activities in its scope
/// (D9): switching scope keeps what was decrypted and asks consent only for
/// the rest.
///
/// A selection's Overview can frame the whole trip and show the rest of it
/// faded (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md, U4). Faded widens the
/// geometry sent to the whole trip (D6). The whole-trip framing of an
/// encrypted trip sends only a box of the activities outside the selection
/// ([tripBoundsOf], D5): the lines decrypted to make it are dropped at once
/// and never join the consented tracks (D10, review R1-1).
///
/// The format, Wide or Mobile (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md, U4), can
/// be chosen and is sent only when the server's plan lists Mobile (D1).
library;

import 'dart:convert';

import 'package:flutter/foundation.dart';

import '../api/client.dart';
import '../api/video_api.dart';
import '../billing/billing_service.dart' show QuotaError;
import '../core/project_ref.dart';
import '../crypto/e2ee_crypto.dart' show EncryptedField;
import '../crypto/encryption.dart';
import '../map/polyline_decoder.dart';
import '../track_metrics/polyline_encoder.dart';
import 'video_selection.dart';

// The encoder now lives in track_metrics/; callers of this module still get it.
export '../track_metrics/polyline_encoder.dart' show encodePolyline;

/// Reveals one stored field; `encryption.reveal` in production.
typedef FieldRevealer = Future<String?> Function(String? value);

/// Fetches one activity's stored geometry (the track editor's
/// `GET …/activities/{id}/track`, still encrypted); null when the trip has no
/// such activity. Throws when the request fails.
typedef TrackFetcher = Future<Map<String, dynamic>?> Function(int activityId);

/// The consent geometry for [ids]: each activity's decrypted track, or for
/// one that has no track its decrypted start and end as a 2-point line.
///
/// A track already merged into [activities] by the details fetch is used as
/// is. Otherwise — `/meta` defers polylines, so null there does not mean "no
/// track" — the activity's stored geometry is fetched with [fetchTrack] and
/// decrypted here; only when that confirms there is no track do the
/// endpoints stand in for it.
///
/// `missing` lists the ids this device could not decrypt (locked encryption,
/// a wrong key, or no geometry at all). `fetchFailed` is set when a fetch
/// failed; fetching stops there, since nothing is sent unless every
/// activity is there. [onProgress] is called with how many of [ids] are done.
Future<({Map<int, String> geometry, List<int> missing, bool fetchFailed})>
    buildConsentGeometry(
  List<int> ids,
  List<Map<String, dynamic>> activities, {
  required TrackFetcher fetchTrack,
  FieldRevealer? reveal,
  void Function(int done)? onProgress,
}) async {
  final doReveal = reveal ?? encryption.reveal;
  final byId = {for (final a in activities) a['id']?.toString(): a};
  final geometry = <int, String>{};
  final missing = <int>[];
  var done = 0;
  for (final id in ids) {
    var a = byId[id.toString()];
    if (a == null || _polylineOf(a) == null) {
      try {
        a = await fetchTrack(id);
      } catch (_) {
        return (geometry: geometry, missing: missing, fetchFailed: true);
      }
    }
    final line = a == null ? null : await _activityLine(a, doReveal);
    if (line == null) {
      missing.add(id);
    } else {
      geometry[id] = line;
    }
    onProgress?.call(++done);
  }
  return (geometry: geometry, missing: missing, fetchFailed: false);
}

bool _plain(String? v) =>
    v != null && v.isNotEmpty && !EncryptedField.isEnvelope(v);

String? _polylineOf(Map<String, dynamic> a) {
  final map = a['map'];
  final p = map is Map ? map['summary_polyline'] : null;
  return p is String && p.isNotEmpty ? p : null;
}

/// [a]'s track, decrypted; its endpoints when it has no track; null when
/// either can't be decrypted. A track that stays ciphertext is null, never
/// the endpoints: a straight line would silently stand in for a real track.
Future<String?> _activityLine(
    Map<String, dynamic> a, FieldRevealer reveal) async {
  final stored = _polylineOf(a);
  if (stored != null) {
    final polyline = await reveal(stored);
    if (!_plain(polyline)) return null;
    try {
      if (decodePolyline(polyline!).length >= 2) return polyline;
    } catch (_) {
      // Not a polyline after all — fall back to the endpoints.
    }
  }
  final start = await _latLng(a['start_latlng'], a['start_latlng_enc'], reveal);
  final end = await _latLng(a['end_latlng'], a['end_latlng_enc'], reveal);
  if (start == null || end == null) return null;
  return encodePolyline([start, end]);
}

/// `[lat, lon]` from the revealed [value], else from decrypting [enc].
Future<(double, double)?> _latLng(
    dynamic value, dynamic enc, FieldRevealer reveal) async {
  var v = value;
  if (v is! List && enc is String) {
    final revealed = await reveal(enc);
    if (!_plain(revealed)) return null;
    try {
      v = jsonDecode(revealed!);
    } catch (_) {
      return null;
    }
  }
  if (v is! List || v.length < 2 || v[0] is! num || v[1] is! num) return null;
  return ((v[0] as num).toDouble(), (v[1] as num).toDouble());
}

/// Where a preview is (docs/plans/VIDEO_PREVIEW_PLAN.md, U4). Independent of
/// [VideoRequestPhase]: the video can be created while a preview renders.
enum VideoPreviewPhase {
  /// None asked for, or the last one expired.
  idle,

  /// The preview is being requested.
  requesting,

  /// Queued, waiting for a worker.
  pending,

  /// A worker is rendering it.
  running,

  /// [VideoRequestNotifier.previewBytes] holds it.
  done,

  /// The server failed it.
  failed,

  /// Still waiting for a worker after [kPreviewPendingDeadline].
  busy,

  /// Still rendering after [kPreviewRunningDeadline].
  tooLong,

  /// A 429: [VideoRequestNotifier.previewRetryAfterS] says for how long.
  rateLimited,

  /// A 503: no broker or no worker to render it.
  unavailable,

  /// Anything else: [VideoRequestNotifier.previewError] says what.
  error,
}

/// How often a preview's status is polled.
const kPreviewPollInterval = Duration(seconds: 2);

/// Previews share a queue with other jobs (D5), so the wait for a worker can
/// be minutes; past this the dialog stops waiting.
const kPreviewPendingDeadline = Duration(minutes: 10);

/// Past the server's 300 s job timeout, so a slow render that succeeds is
/// never abandoned.
const kPreviewRunningDeadline = Duration(minutes: 6);

/// The settings a preview was made for; any change makes it out of date.
/// [lengthS] is the fit length (null in real-time), [secondsPerDay] the
/// real-time pace (null in fit). [format] is the one the preview renders in,
/// which also gives its shape (MOBILE_VIDEO_FORMAT_PLAN D5).
typedef VideoPreviewSettings = ({
  int? lengthS,
  double? secondsPerDay,
  bool selectionOnly,
  String camera,
  bool framingTrip,
  bool faded,
  int height,
  String format,
});

/// What the consent step interrupted, to resume once accepted. [scope] is
/// the plan of a scope or overview-option switch, which declining undoes
/// (review U6R1-2, VIDEO_OVERVIEW_FRAMING_PLAN D9).
enum _ConsentFor { plan, scope, submit, preview }

enum VideoRequestPhase {
  loading,

  /// The plan is there and a video can be requested.
  ready,

  /// The server needs consent geometry; ask the user.
  consentNeeded,

  /// The user said no. Nothing was sent.
  declined,

  /// The user said no to the full trip's consent while a selection can be
  /// made (review I1-1): nothing was sent, and only the scope can be chosen,
  /// so a selection asks consent for its own days only (D9).
  fullTripDeclined,

  /// No broker, `video` worker or ffmpeg on the server (plan or 409 says
  /// so, or a 503). No consent is asked for and nothing is sent.
  unavailable,

  /// No video left this month (plan or 409 says so): [VideoRequestNotifier.quota]
  /// says how many were used. No consent is asked for and nothing is sent.
  noneLeft,

  /// A 402: [VideoRequestNotifier.quotaError] says which limit.
  quotaExceeded,
  error,
  submitting,

  /// The job exists: [VideoRequestNotifier.jobId].
  started,
}

class VideoRequestNotifier extends ChangeNotifier {
  final ProjectRef ref;

  /// The trip's activities as `ProjectNotifier` holds them (decrypted when
  /// encryption is unlocked).
  final List<Map<String, dynamic>> Function() activities;
  final ApiClient? client;
  final FieldRevealer? reveal;

  /// Fetches an activity's stored track for consent; defaults to
  /// `GET …/activities/{id}/track` through [client].
  final TrackFetcher? fetchTrack;

  /// What the trip view had selected when the dialog opened; null when
  /// nothing was, and then "Selection only" can't be chosen.
  final VideoSelection? selection;

  /// The preview deadlines' clock and poll wait; injectable for tests.
  final DateTime Function() _now;
  final Future<void> Function(Duration) _wait;

  VideoRequestNotifier({
    required this.ref,
    required this.activities,
    this.client,
    this.reveal,
    this.fetchTrack,
    this.selection,
    DateTime Function()? now,
    Future<void> Function(Duration)? wait,
  })  : _now = now ?? DateTime.now,
        _wait = wait ?? ((d) => Future<void>.delayed(d));

  VideoRequestPhase phase = VideoRequestPhase.loading;
  VideoPlan? plan;

  /// The quota a 409 carried, until a plan replaces it.
  VideoQuota? _consentQuota;

  /// The requester's quota, from the plan or else the 409.
  VideoQuota? get quota => plan?.quota ?? _consentQuota;

  int lengthS = 60;
  int? height;

  /// Real-time pacing (D3): every day gets [secondsPerDay] seconds, and the
  /// length comes from the plan's `real_time_lengths`.
  bool realTime = false;
  double secondsPerDay = 1.0;

  /// Only the [selection]'s days (D7).
  bool selectionOnly = false;

  /// The server takes 10 s, real-time and "Selection only": assumed until a
  /// plan says otherwise (review U6R1-4).
  bool get _lengthOptions => plan?.lengthOptions ?? true;

  /// A selection with at least one day, and a server that takes it:
  /// "Selection only" can be chosen.
  bool get canSelectOnly =>
      _lengthOptions && selection?.days.isNotEmpty == true;

  /// The plan has a day axis: real-time can be chosen (D3, review R1-6).
  bool get canRealTime => _lengthOptions && (plan?.days ?? 0) > 0;

  /// The length of the video these settings make, in seconds; null in
  /// real-time when that pace is over [kVideoMaxLengthS] (or there is no
  /// day axis), and then nothing can be made.
  double? get videoLengthS => realTime
      ? plan?.realTimeLengths[realTimeKey(secondsPerDay)]
      : lengthS.toDouble();

  /// The `seconds_per_day` sent: only in real-time.
  double? get _secondsPerDayOut => realTime ? secondsPerDay : null;

  /// The `days` sent, sorted: only with "Selection only".
  List<String>? get _daysOut =>
      selectionOnly && canSelectOnly ? (selection!.days.toList()..sort()) : null;

  /// The consent geometry a request sends: everything decrypted for the
  /// full trip, only the selected days' activities for a selection (D9),
  /// and everything again for a selection with the faded rest of the trip,
  /// which draws every track (VIDEO_OVERVIEW_FRAMING_PLAN D6). Null when
  /// there is none for this scope.
  Map<int, String>? get _scopedGeometry {
    final g = _geometry;
    if (g == null || _daysOut == null || _contextOut != null) return g;
    final ids = selection!.activityIds;
    final scoped = {
      for (final e in g.entries)
        if (ids.contains(e.key)) e.key: e.value,
    };
    return scoped.isEmpty ? null : scoped;
  }

  /// The dialog's camera choice: 'variable', 'overview' or 'fixed'.
  String cameraChoice = kVideoCameraDefault;

  /// With Fixed zoom: whether flights and long legs zoom out (`fixed`) or
  /// the whole video stays at one zoom (`fixed_strict`).
  bool fixedZoomOut = true;

  /// The `camera` field sent with the plan and the job (D1).
  String get camera => cameraChoice == 'fixed'
      ? (fixedZoomOut ? 'fixed' : 'fixed_strict')
      : cameraChoice;

  /// With Overview and "Selection only": frame the whole trip rather than
  /// the selection (VIDEO_OVERVIEW_FRAMING_PLAN D9).
  bool overviewFramingTrip = false;

  /// With Overview and "Selection only": draw the rest of the trip, faded.
  bool overviewFaded = false;

  /// The overview options can be chosen: the camera is Overview, "Selection
  /// only" is on and the server takes them (D8). Otherwise they keep their
  /// values but are neither shown nor sent.
  bool get canOverviewOptions =>
      camera == 'overview' &&
      _daysOut != null &&
      plan?.overviewOptions == true;

  /// The `overview_framing` sent: only when not the default.
  String? get _framingOut =>
      canOverviewOptions && overviewFramingTrip ? 'trip' : null;

  /// The `overview_context` sent: only when not the default.
  String? get _contextOut =>
      canOverviewOptions && overviewFaded ? 'faded' : null;

  /// The `trip_bounds` sent: with the whole-trip framing, not faded, the
  /// only case the server reads it (D5).
  TripBounds? get _tripBoundsOut =>
      _framingOut != null && _contextOut == null ? _tripBounds : null;

  /// Whether requests carry the box of the trip's encrypted activities.
  bool get sendsTripBounds => _tripBoundsOut != null;

  /// The dialog's format choice: `wide` (16:9) or `mobile` (9:16). Wide each
  /// time the dialog opens (MOBILE_VIDEO_FORMAT_PLAN D7).
  String format = kVideoFormatDefault;

  /// The format can be chosen: the server's plan lists Mobile (D1). An older
  /// server would ignore it and make a Wide video.
  bool get canChooseFormat => plan?.mobileFormat == true;

  /// The `format` sent: only to a server that lists it.
  String? get _formatOut => canChooseFormat ? format : null;
  QuotaError? quotaError;
  String? errorMessage;
  int? jobId;

  /// Encrypted activities the server asked consent for.
  List<int> consentIds = const [];

  /// Encrypted activities outside the selection whose box the server asked
  /// for (`bounds_required`, VIDEO_OVERVIEW_FRAMING_PLAN D5), in item order.
  List<int> boundsIds = const [];

  /// The consent geometry, once accepted. Memory only, this request only.
  /// Never holds a line decrypted only for the box (D10, review R1-1).
  Map<int, String>? _geometry;

  /// The box of [boundsIds], once accepted (D5). Memory only, this request
  /// only.
  TripBounds? _tripBounds;

  /// The [boundsIds] no consented track covers: the ones a consent has to
  /// decrypt for the box. A consented track already says more than the box
  /// would, so it is used without asking again (D10).
  List<int> get boundsToAsk => [
        for (final id in boundsIds)
          if (_geometry?.containsKey(id) != true) id,
      ];

  /// How many activities accepting the consent decrypts: [consentIds] for
  /// their tracks, [boundsToAsk] for the box alone.
  int get consentDecryptCount => consentIds.length + boundsToAsk.length;

  /// What the consent step interrupted.
  _ConsentFor _consentFor = _ConsentFor.plan;

  /// With [_ConsentFor.preview]: the phase the preview's 409 found, which
  /// accepting or declining puts back (a used-up month stays used up).
  VideoRequestPhase _phaseBeforeConsent = VideoRequestPhase.ready;

  /// With [_ConsentFor.scope]: the dialog before the scope or overview-option
  /// switch, which declining puts back; the geometry and the preview stay.
  ({
    bool selectionOnly,
    bool overviewFramingTrip,
    bool overviewFaded,
    VideoPlan? plan,
    VideoRequestPhase phase,
    QuotaError? quotaError,
    String? errorMessage,
  })? _beforeScopeSwitch;

  /// How many of the [consentDecryptCount] activities have been fetched and
  /// decrypted, while [acceptConsent] runs; null otherwise.
  int? consentProgress;

  /// How many decrypted tracks this request will send.
  int get consentedCount => _scopedGeometry?.length ?? 0;

  VideoPreviewPhase previewPhase = VideoPreviewPhase.idle;

  /// The last preview made, animated WebP; kept while another is made.
  Uint8List? previewBytes;

  /// The settings [previewBytes] was made for.
  VideoPreviewSettings? previewSettings;

  /// With [VideoPreviewPhase.rateLimited]: seconds until the next preview.
  int? previewRetryAfterS;

  /// With [VideoPreviewPhase.error].
  String? previewError;

  /// Bumped by each preview: an older poll loop sees it and stops.
  int _previewGen = 0;

  VideoPreviewSettings? get _settings {
    final h = height;
    return h == null
        ? null
        : (
            lengthS: realTime ? null : lengthS,
            secondsPerDay: _secondsPerDayOut,
            selectionOnly: _daysOut != null,
            camera: camera,
            framingTrip: _framingOut != null,
            faded: _contextOut != null,
            height: h,
            format: _formatOut ?? kVideoFormatDefault,
          );
  }

  /// A preview is shown but the length, pacing, scope, camera, overview
  /// options, resolution or format changed since.
  bool get previewOutOfDate =>
      previewBytes != null && previewSettings != _settings;

  /// The video is longer than a preview renders (D11): the preview shows
  /// only its first [kPreviewMaxLengthS] seconds.
  bool get previewIsPartial =>
      (videoLengthS ?? 0) > kPreviewMaxLengthS;

  bool get previewInFlight =>
      previewPhase == VideoPreviewPhase.requesting ||
      previewPhase == VideoPreviewPhase.pending ||
      previewPhase == VideoPreviewPhase.running;

  /// Previews are free (D3) and render on the default queue, so neither the
  /// monthly quota nor the `video` worker being down gates them. A
  /// real-time video over the maximum can't be previewed either.
  bool get canPreview =>
      _previewable(phase) &&
      height != null &&
      videoLengthS != null &&
      !previewInFlight;

  static bool _previewable(VideoRequestPhase p) =>
      p == VideoRequestPhase.ready ||
      p == VideoRequestPhase.quotaExceeded ||
      p == VideoRequestPhase.noneLeft ||
      p == VideoRequestPhase.unavailable;

  bool get canSubmit =>
      phase == VideoRequestPhase.ready &&
      height != null &&
      videoLengthS != null &&
      quota?.exhausted != true;

  /// Once the dialog is gone nothing new is sent: a job created then would
  /// be charged and never shown.
  bool _disposed = false;

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }

  void _set(VideoRequestPhase p) {
    if (_disposed) return;
    phase = p;
    notifyListeners();
  }

  Future<Map<String, dynamic>?> _fetchTrack(int id) async {
    final f = fetchTrack;
    if (f != null) return f(id);
    final data =
        await (client ?? api).get(ref.path('/activities/$id/track'));
    return data as Map<String, dynamic>;
  }

  /// One of the plan's [VideoPlan.lengths]; anything else is ignored.
  void setLength(int s) {
    if (plan != null && !plan!.lengths.contains(s)) return;
    lengthS = s;
    notifyListeners();
  }

  void setCamera(String choice) {
    cameraChoice = choice;
    notifyListeners();
  }

  void setFixedZoomOut(bool on) {
    fixedZoomOut = on;
    notifyListeners();
  }

  /// Turns real-time on or off. The plan already answers for both pacings,
  /// so nothing is asked again; it can't be turned on without a day axis.
  void setRealTime(bool on) {
    if (on && !canRealTime) return;
    realTime = on;
    notifyListeners();
  }

  /// One of [kSecondsPerDaySteps]; anything else is ignored.
  void setSecondsPerDay(double s) {
    if (!kSecondsPerDaySteps.contains(s)) return;
    secondsPerDay = s;
    notifyListeners();
  }

  /// Switches between the full trip and the selection, and plans the new
  /// scope: its clip counts, days and lengths differ, and so does the
  /// consent it needs (D9) — a 409 then lists only what isn't decrypted yet.
  /// Declining that consent goes back to the scope there was.
  Future<void> setSelectionOnly(bool on) async {
    if (on && !canSelectOnly) return;
    if (on == selectionOnly) return;
    _beforeScopeSwitch = _snapshot();
    selectionOnly = on;
    quotaError = null;
    await _loadPlan(scopeSwitch: true);
  }

  /// Frames the whole trip, or the selection (VIDEO_OVERVIEW_FRAMING_PLAN
  /// D9). A change in what is sent re-plans as a scope switch does, so the
  /// consent it needs is asked before Create, and declining it goes back.
  Future<void> setOverviewFramingTrip(bool on) =>
      _setOverview(() => overviewFramingTrip = on);

  /// Shows the rest of the trip faded, or not; as [setOverviewFramingTrip].
  Future<void> setOverviewFaded(bool on) =>
      _setOverview(() => overviewFaded = on);

  Future<void> _setOverview(void Function() change) async {
    final before = _snapshot();
    final sent = (_framingOut, _contextOut);
    change();
    if ((_framingOut, _contextOut) == sent) {
      notifyListeners();
      return;
    }
    _beforeScopeSwitch = before;
    quotaError = null;
    await _loadPlan(scopeSwitch: true);
  }

  /// What declining a switch's consent puts back.
  ({
    bool selectionOnly,
    bool overviewFramingTrip,
    bool overviewFaded,
    VideoPlan? plan,
    VideoRequestPhase phase,
    QuotaError? quotaError,
    String? errorMessage,
  }) _snapshot() => (
        selectionOnly: selectionOnly,
        overviewFramingTrip: overviewFramingTrip,
        overviewFaded: overviewFaded,
        plan: plan,
        phase: phase,
        quotaError: quotaError,
        errorMessage: errorMessage,
      );

  void setHeight(int h) {
    height = h;
    // A refused resolution is fixed by picking another; a used-up month isn't.
    if (phase == VideoRequestPhase.quotaExceeded &&
        quotaError?.resource == 'video_height') {
      quotaError = null;
      phase = VideoRequestPhase.ready;
    }
    notifyListeners();
  }

  /// `wide` or `mobile`; anything else, or any choice on a server that
  /// doesn't list Mobile, is ignored. The plan doesn't depend on the format,
  /// so nothing is asked again.
  void setFormat(String f) {
    if (!canChooseFormat || !plan!.formats.contains(f)) return;
    format = f;
    notifyListeners();
  }

  /// Fetches the plan for the current settings and any consented geometry,
  /// keeps it and a resolution it allows. Throws what the request throws.
  Future<VideoPlan> _fetchPlan() async {
    final p = await fetchVideoPlan(
        ref: ref,
        lengthS: lengthS,
        camera: camera,
        secondsPerDay: _secondsPerDayOut,
        days: _daysOut,
        overviewFraming: _framingOut,
        overviewContext: _contextOut,
        tripBounds: _tripBoundsOut,
        format: _formatOut,
        geometry: _scopedGeometry,
        client: client);
    plan = p;
    // A scope without a dated leg has no real-time video (review R1-6).
    if (p.days == 0) realTime = false;
    if (!p.lengthOptions) {
      // An older server answered: it made this plan for the full trip, and
      // takes none of the new options (review U6R1-4).
      selectionOnly = false;
      realTime = false;
      if (!p.lengths.contains(lengthS)) {
        lengthS = p.lengths.reduce(
            (a, b) => (a - lengthS).abs() <= (b - lengthS).abs() ? a : b);
      }
    }
    final allowed = p.resolutions;
    if (height == null || !allowed.contains(height)) {
      height = allowed.isEmpty ? null : allowed.last;
    }
    return p;
  }

  Future<void> loadPlan() => _loadPlan();

  /// [scopeSwitch]: planning a new scope, whose consent can be declined
  /// without ending the request.
  Future<void> _loadPlan({bool scopeSwitch = false}) async {
    errorMessage = null;
    _set(VideoRequestPhase.loading);
    try {
      final p = await _fetchPlan();
      _set(!p.available
          ? VideoRequestPhase.unavailable
          : p.quota.exhausted
              ? VideoRequestPhase.noneLeft
              : VideoRequestPhase.ready);
    } catch (e) {
      await _fail(e, forSubmit: false, scopeSwitch: scopeSwitch);
    }
  }

  Future<void> submit() async {
    final h = height;
    if (h == null ||
        _disposed ||
        quota?.exhausted == true ||
        videoLengthS == null) {
      return;
    }
    errorMessage = null;
    quotaError = null;
    _set(VideoRequestPhase.submitting);
    try {
      jobId = await createVideoJob(
          ref: ref,
          lengthS: lengthS,
          height: h,
          camera: camera,
          secondsPerDay: _secondsPerDayOut,
          days: _daysOut,
          overviewFraming: _framingOut,
          overviewContext: _contextOut,
          tripBounds: _tripBoundsOut,
          format: _formatOut,
          geometry: _scopedGeometry,
          client: client);
      _geometry = null;
      _tripBounds = null;
      _set(VideoRequestPhase.started);
    } catch (e) {
      await _fail(e, forSubmit: true);
    }
  }

  /// Fetches and decrypts the asked-for activities on this device and
  /// resumes what the 409 interrupted. Sends nothing when any of them can't
  /// be fetched or decrypted. [consentIds]' tracks join the consented
  /// geometry; [boundsIds] give only the box, from consented tracks where
  /// there are, else from lines decrypted here and dropped once it is made
  /// (VIDEO_OVERVIEW_FRAMING_PLAN D10, review R1-1).
  Future<void> acceptConsent() async {
    final boxOnly = boundsToAsk;
    consentProgress = consentDecryptCount > 0 ? 0 : null;
    _set(VideoRequestPhase.loading);
    final built = await buildConsentGeometry(
        [...consentIds, ...boxOnly], activities(),
        fetchTrack: _fetchTrack, reveal: reveal, onProgress: (done) {
      consentProgress = done;
      if (!_disposed) notifyListeners();
    });
    consentProgress = null;
    if (_disposed) return;
    if (built.fetchFailed) {
      errorMessage = "Couldn't load this trip's encrypted tracks. Check your "
          'connection and try again.';
      _set(VideoRequestPhase.error);
      return;
    }
    if (built.missing.isNotEmpty) {
      errorMessage = "Some of this trip's encrypted activities can't be "
          'decrypted on this device. Unlock encryption and try again.';
      _set(VideoRequestPhase.error);
      return;
    }
    if (consentIds.isNotEmpty) {
      _geometry = {
        ...?_geometry,
        for (final id in consentIds) id: built.geometry[id]!,
      };
    }
    if (boundsIds.isNotEmpty) {
      _tripBounds = tripBoundsOf([
        for (final id in boundsIds) _geometry?[id] ?? built.geometry[id]!,
      ]);
    }
    switch (_consentFor) {
      case _ConsentFor.submit:
        await submit();
      case _ConsentFor.plan:
        await loadPlan();
      case _ConsentFor.scope:
        await _loadPlan(scopeSwitch: true);
      case _ConsentFor.preview:
        // An encrypted trip's plan is empty without its geometry while no
        // video can be made; with it the clip counts are real. The phase
        // stays what the preview's 409 found, and a failed reload keeps the
        // previous plan: the preview goes ahead either way.
        try {
          await _fetchPlan();
        } catch (_) {
          // Keep the plan there was.
        }
        if (_disposed) return;
        _set(_phaseBeforeConsent);
        await preview();
    }
  }

  /// Declining ends the request, except for a preview: the dialog goes back
  /// to where it was and no preview is made; for a scope switch: the dialog
  /// goes back to the scope, plan and phase before it, keeping the geometry
  /// already consented to and the preview (review U6R1-2); and for the full
  /// trip while a selection can be made: only the scope is offered, the
  /// geometry kept (review I1-1).
  void declineConsent() {
    if (_consentFor == _ConsentFor.preview) {
      _setPreview(VideoPreviewPhase.idle);
      _set(_phaseBeforeConsent);
      return;
    }
    if (_consentFor == _ConsentFor.plan && canSelectOnly && !selectionOnly) {
      _set(VideoRequestPhase.fullTripDeclined);
      return;
    }
    final before = _beforeScopeSwitch;
    // A switch made before any plan has nowhere to go back to, unless the
    // dialog was showing the scope without one: after a declined full trip
    // or an error.
    if (_consentFor == _ConsentFor.scope &&
        before != null &&
        (before.plan != null ||
            before.phase == VideoRequestPhase.fullTripDeclined ||
            before.phase == VideoRequestPhase.error)) {
      selectionOnly = before.selectionOnly;
      overviewFramingTrip = before.overviewFramingTrip;
      overviewFaded = before.overviewFaded;
      plan = before.plan;
      quotaError = before.quotaError;
      errorMessage = before.errorMessage;
      _set(before.phase);
      return;
    }
    _geometry = null;
    _tripBounds = null;
    _set(VideoRequestPhase.declined);
  }

  /// A 409 that asks only for the box of activities whose tracks were
  /// already consented to needs no new consent (D10): the box is made from
  /// them and the interrupted step resumes. Only once per box, so a server
  /// that keeps asking gets the consent dialog rather than a loop.
  Future<void> _acceptIfNothingToAsk() async {
    if (consentIds.isEmpty &&
        boundsIds.isNotEmpty &&
        boundsToAsk.isEmpty &&
        _tripBounds == null) {
      await acceptConsent();
    }
  }

  void _setPreview(VideoPreviewPhase p) {
    if (_disposed) return;
    previewPhase = p;
    notifyListeners();
  }

  /// Requests a preview of the current settings with any consented geometry,
  /// polls it until it is done or a deadline passes, then fetches it. A 409
  /// asks for consent ([VideoRequestPhase.consentNeeded]); [acceptConsent]
  /// then asks again.
  Future<void> preview() async {
    final settings = _settings;
    if (settings == null || _disposed || !canPreview) return;
    final gen = ++_previewGen;
    bool stale() => _disposed || gen != _previewGen;
    previewError = null;
    previewRetryAfterS = null;
    _setPreview(VideoPreviewPhase.requesting);
    final int id;
    try {
      id = await createVideoPreview(
          ref: ref,
          lengthS: settings.lengthS ?? lengthS,
          height: settings.height,
          camera: settings.camera,
          secondsPerDay: settings.secondsPerDay,
          days: _daysOut,
          overviewFraming: _framingOut,
          overviewContext: _contextOut,
          tripBounds: _tripBoundsOut,
          format: _formatOut,
          geometry: _scopedGeometry,
          client: client);
    } catch (e) {
      if (!stale()) await _previewFailed(e);
      return;
    }
    if (stale()) return;
    _setPreview(VideoPreviewPhase.pending);
    final queuedAt = _now();
    DateTime? runningSince;
    while (true) {
      await _wait(kPreviewPollInterval);
      if (stale()) return;
      VideoJobStatus? s;
      try {
        s = await fetchVideoPreviewStatus(ref: ref, jobId: id, client: client);
      } on ApiException catch (e) {
        // A 4xx won't change by asking again; anything else may be a blip.
        if (e.statusCode >= 400 && e.statusCode < 500) {
          if (!stale()) await _previewFailed(e);
          return;
        }
      } catch (_) {
        // Transient network hiccup — keep polling until a deadline.
      }
      if (stale()) return;
      if (s != null) {
        if (s.isFailed) return _setPreview(VideoPreviewPhase.failed);
        if (s.isExpired) return _setPreview(VideoPreviewPhase.idle);
        if (s.isDone) return _fetchPreview(id, settings, gen);
        if (s.status == 'running') runningSince ??= _now();
      }
      final t = _now();
      final since = runningSince;
      if (since != null) {
        if (t.difference(since) > kPreviewRunningDeadline) {
          return _setPreview(VideoPreviewPhase.tooLong);
        }
        if (previewPhase != VideoPreviewPhase.running) {
          _setPreview(VideoPreviewPhase.running);
        }
      } else if (t.difference(queuedAt) > kPreviewPendingDeadline) {
        return _setPreview(VideoPreviewPhase.busy);
      }
    }
  }

  Future<void> _fetchPreview(
      int id, VideoPreviewSettings settings, int gen) async {
    final Uint8List bytes;
    try {
      bytes = await fetchVideoPreviewBytes(ref: ref, jobId: id, client: client);
    } catch (_) {
      if (_disposed || gen != _previewGen) return;
      previewError = "Couldn't load the preview. Please try again.";
      return _setPreview(VideoPreviewPhase.error);
    }
    if (_disposed || gen != _previewGen) return;
    previewBytes = bytes;
    previewSettings = settings;
    _setPreview(VideoPreviewPhase.done);
  }

  /// A refused preview request. Its 409 carries the monthly video quota and
  /// `available: true` whatever they are (previews are free and render on
  /// another worker), so neither is read here.
  Future<void> _previewFailed(Object e) async {
    if (e is ApiException) {
      final consent = VideoConsentRequired.fromApiException(e);
      if (consent != null) {
        // The video's own request moved on meanwhile (it is being created,
        // or asks consent itself): that step owns the phase, and it will ask
        // for the same consent if it needs it.
        if (!_previewable(phase)) return _setPreview(VideoPreviewPhase.idle);
        consentIds = consent.activityIds;
        boundsIds = consent.boundsIds;
        _consentFor = _ConsentFor.preview;
        _phaseBeforeConsent = phase;
        previewPhase = VideoPreviewPhase.idle;
        _set(VideoRequestPhase.consentNeeded);
        return _acceptIfNothingToAsk();
      }
      final limited = VideoPreviewRateLimited.fromApiException(e);
      if (limited != null) {
        previewRetryAfterS = limited.retryAfterS;
        return _setPreview(VideoPreviewPhase.rateLimited);
      }
      if (e.statusCode == 503) {
        return _setPreview(VideoPreviewPhase.unavailable);
      }
      previewError = e.statusCode == 422
          ? _errorDetail(e.body)
          : 'Could not make the preview. Please try again.';
    } else {
      previewError = 'Could not make the preview. Please try again.';
    }
    _setPreview(VideoPreviewPhase.error);
  }

  Future<void> _fail(Object e,
      {required bool forSubmit, bool scopeSwitch = false}) async {
    if (e is ApiException) {
      final consent = VideoConsentRequired.fromApiException(e);
      if (consent != null) {
        // Never ask consent for a video that can't be made.
        if (consent.available == false) {
          _set(VideoRequestPhase.unavailable);
          return;
        }
        if (consent.quota?.exhausted == true) {
          _consentQuota = consent.quota;
          _set(VideoRequestPhase.noneLeft);
          return;
        }
        consentIds = consent.activityIds;
        boundsIds = consent.boundsIds;
        _consentFor = forSubmit
            ? _ConsentFor.submit
            : scopeSwitch
                ? _ConsentFor.scope
                : _ConsentFor.plan;
        _set(VideoRequestPhase.consentNeeded);
        return _acceptIfNothingToAsk();
      }
      final quota = QuotaError.fromApiException(e);
      if (quota != null) {
        quotaError = quota;
        _set(VideoRequestPhase.quotaExceeded);
        return;
      }
      if (e.statusCode == 503) {
        _set(VideoRequestPhase.unavailable);
        return;
      }
      errorMessage = e.statusCode == 422
          ? _errorDetail(e.body)
          : 'Could not ${forSubmit ? 'start' : 'plan'} the video. Please try again.';
    } else {
      errorMessage =
          'Could not ${forSubmit ? 'start' : 'plan'} the video. Please try again.';
    }
    _set(VideoRequestPhase.error);
  }
}

/// A 422's reason: the `message` of a `{code, message}` detail
/// (`video_too_long`, `no_dates`), else what [apiErrorDetail] reads.
String _errorDetail(String body) {
  try {
    final decoded = jsonDecode(body);
    final detail = decoded is Map ? decoded['detail'] : null;
    if (detail is Map && detail['message'] is String) {
      return detail['message'] as String;
    }
  } on FormatException {
    // Not JSON: apiErrorDetail shows it as it came.
  }
  return apiErrorDetail(body);
}
