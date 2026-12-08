/// Client for the trip-video endpoints in `api/video.py`
/// (docs/plans/TRIP_VIDEO_PLAN.md, U7):
///
///   POST /api/projects/{trip_id}/video/plan              -> [VideoPlan]
///   POST /api/projects/{trip_id}/video                   -> {job_id}
///   GET  /api/projects/{trip_id}/video/{job_id}          -> [VideoJobStatus]
///   GET  /api/projects/{trip_id}/video/{job_id}/download -> the MP4
///   GET  /api/video/{token}                              -> [VideoJobStatus]
///   GET  /api/video/{token}/download                     -> the MP4 (no session)
///   POST /api/projects/{trip_id}/video/preview           -> {job_id}
///   GET  /api/projects/{trip_id}/video/preview/{job_id}  -> [VideoJobStatus]
///   GET  /api/projects/{trip_id}/video/preview/{job_id}/bytes -> the WebP
///
/// One-shot calls only, like `poster_job_notifier.dart`: the request flow
/// lives in `video_job_notifier.dart` and the poll loop in
/// `video_status_card.dart`. Errors come back as the [ApiException] the
/// server's status maps to; [VideoConsentRequired.fromApiException] reads a
/// 409, `QuotaError.fromApiException` a 402 and
/// [VideoPreviewRateLimited.fromApiException] a preview's 429.
///
/// A selection's overview framing and faded rest of the trip
/// (docs/plans/VIDEO_OVERVIEW_FRAMING_PLAN.md, U4) go with the length
/// options; [tripBoundsOf] builds the box an encrypted trip's whole-trip
/// framing sends instead of tracks (D5).
///
/// The format, Wide or Mobile (docs/plans/MOBILE_VIDEO_FORMAT_PLAN.md, U4),
/// goes with the plan, create and preview, and only to a server whose plan
/// lists it in [VideoPlan.formats] (D1).
///
/// One plan answers both scopes (docs/plans/VIDEO_PLAN_ONCE_PLAN.md, D1): it
/// is sent the selection as `selection_days` and returns the full trip's
/// [VideoScopeFigures] and the selection's, so the dialog switches between
/// them without asking again. The overview options and `trip_bounds` go only
/// with create and preview, never with the plan (D2), and the plan never
/// answers 409 (D3).
library;

import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import '../core/project_ref.dart';
import '../map/polyline_decoder.dart';
import 'client.dart';

/// The lengths every plan may pick (D11; 10 s from
/// docs/plans/VIDEO_LENGTH_OPTIONS_PLAN.md, D1).
const kVideoLengths = [10, 30, 60, 90];

/// The lengths a server older than VIDEO_LENGTH_OPTIONS_PLAN takes: it
/// refuses 10 s with a 422 (review U6R1-4).
const _kOlderServerLengths = [30, 60, 90];

/// Real-time seconds per day (VIDEO_LENGTH_OPTIONS_PLAN D3): 0.5 to 10 in
/// steps of 0.5, as the server's `REAL_TIME_STEPS`.
final kSecondsPerDaySteps = [for (var k = 1; k <= 20; k++) k / 2];

/// The longest real-time video (D6). The plan says when a choice is over it
/// (a null length); this is only for saying so.
const kVideoMaxLengthS = 180;

/// A preview renders at most this much of the video (D11).
const kPreviewMaxLengthS = 90;

/// The key [VideoPlan.realTimeLengths] uses for [secondsPerDay]: "0.5" …
/// "10.0", as the server writes it.
String realTimeKey(double secondsPerDay) => secondsPerDay.toStringAsFixed(1);

/// The server's camera modes (docs/plans/VIDEO_CAMERA_QUALITY_PLAN.md, D1):
/// `variable` (default), `overview`, `fixed` and `fixed_strict`.
const kVideoCameraDefault = 'variable';

/// The default `format` (MOBILE_VIDEO_FORMAT_PLAN D1, D7): 16:9 landscape.
/// `mobile` is 9:16 portrait at the same resolution tier.
const kVideoFormatDefault = 'wide';

/// Planning and creating run the server's timeline over the whole trip, which
/// for a long trip takes longer than a plain JSON call.
const _kPlanTimeout = Duration(seconds: 60);

/// An MP4 of 90 s at 1080p is tens of MB.
const _kDownloadTimeout = Duration(minutes: 5);

/// `QuotaOut`: videos per UTC month. [limit] and [remaining] are null when
/// the requester has no limit.
class VideoQuota {
  final int? limit;
  final int used;
  final int? remaining;

  const VideoQuota({this.limit, this.used = 0, this.remaining});

  bool get unlimited => limit == null;

  /// No video left this month: nothing can be made, so nothing is asked for.
  bool get exhausted => remaining == 0;

  factory VideoQuota.fromJson(Map<String, dynamic> json) => VideoQuota(
        limit: (json['limit'] as num?)?.toInt(),
        used: (json['used'] as num?)?.toInt() ?? 0,
        remaining: (json['remaining'] as num?)?.toInt(),
      );
}

/// What a video of one scope, the full trip or the selection, would be
/// (VIDEO_PLAN_ONCE_PLAN D1): the plan's top-level figures, or those of its
/// `selection`. A scope still waiting for an encrypted trip's consent is
/// "pending" (D4): no leg, zero clip counts, but its [days] are known.
class VideoScopeFigures {
  final int legs;

  /// Clip count per offered length, keyed by seconds.
  final Map<int, int> clipCounts;

  /// Days a real-time video gives screen time to (D3): the selected days, or
  /// every day from the first dated leg to the last. 0 when no leg is dated,
  /// and then real-time isn't offered.
  final int days;

  /// The real-time video's length per seconds-per-day step, keyed by
  /// [realTimeKey]; null over [kVideoMaxLengthS] (D6). Computed by the
  /// server: the client never works a length out itself.
  final Map<String, double?> realTimeLengths;

  /// Trip items that can't be animated (no line, no date…).
  final int skipped;

  const VideoScopeFigures({
    this.legs = 0,
    this.clipCounts = const {},
    this.days = 0,
    this.realTimeLengths = const {},
    this.skipped = 0,
  });

  factory VideoScopeFigures.fromJson(Map<String, dynamic> json) =>
      VideoScopeFigures(
        legs: (json['legs'] as num?)?.toInt() ?? 0,
        clipCounts: {
          for (final e in ((json['clip_counts'] as Map?) ?? const {}).entries)
            if (int.tryParse(e.key.toString()) != null)
              int.parse(e.key.toString()): (e.value as num).toInt(),
        },
        days: (json['days'] as num?)?.toInt() ?? 0,
        realTimeLengths: {
          for (final e
              in ((json['real_time_lengths'] as Map?) ?? const {}).entries)
            e.key.toString(): (e.value as num?)?.toDouble(),
        },
        skipped: (json['skipped'] as List?)?.length ?? 0,
      );
}

/// Why the selection can't be made (VIDEO_PLAN_ONCE_PLAN D5): `selection.error`,
/// `days_outside_trip` or `nothing_to_animate`, with the server's message.
class VideoScopeError {
  final String code;
  final String message;

  const VideoScopeError({required this.code, required this.message});

  /// Null unless [json] is an error with a code.
  static VideoScopeError? fromJson(Object? json) {
    if (json is! Map || json['code'] is! String) return null;
    return VideoScopeError(
        code: json['code'] as String,
        message: json['message'] as String? ?? '');
  }
}

/// `VideoPlanOut`: what a video of the trip would be, for the dialog.
class VideoPlan {
  /// False when the server has no broker, no `video` worker or no ffmpeg to
  /// render with.
  final bool available;

  /// The full trip's figures: the plan's top level.
  final VideoScopeFigures fullTrip;

  /// The selection's figures, when the plan was sent `selection_days` and
  /// the server answers both scopes; null otherwise.
  final VideoScopeFigures? selection;

  /// Why the selection can't be made; null when it can (D5).
  final VideoScopeError? selectionError;

  /// The server answers both scopes in one plan (VIDEO_PLAN_ONCE_PLAN D8).
  /// False when its plan has no `both_scopes: true`: an older server, which
  /// would answer for the full trip whatever the selection, so "Selection
  /// only" is off.
  final bool bothScopes;

  /// The server takes 10 s, real-time and "Selection only"
  /// (VIDEO_LENGTH_OPTIONS_PLAN). False when its plan has neither `days` nor
  /// `real_time_lengths`: an older server, which would drop `days` and make
  /// (and charge) a full-trip video, and refuse 10 s (review U6R1-4).
  final bool lengthOptions;

  /// The server takes `overview_framing`, `overview_context` and
  /// `trip_bounds` (VIDEO_OVERVIEW_FRAMING_PLAN D8). False when its plan
  /// has no `overview_options`: an older server, which would drop them and
  /// frame the selection alone without saying so.
  final bool overviewOptions;

  /// The `format` values the server makes (MOBILE_VIDEO_FORMAT_PLAN D1).
  /// Only `wide` when its plan has no `formats`: an older server, which
  /// would ignore the field and make (and charge) a Wide video.
  final List<String> formats;

  /// This account may turn the TraxJourney mark off (BRAND_MARK_PLAN D6).
  /// False when the plan has no `brand_mark_removable`: an older server.
  final bool brandMarkRemovable;

  final VideoQuota quota;

  /// Heights the requester's plan allows, ascending.
  final List<int> resolutions;

  const VideoPlan({
    required this.available,
    required this.fullTrip,
    this.selection,
    this.selectionError,
    this.bothScopes = true,
    this.lengthOptions = true,
    this.overviewOptions = true,
    this.formats = const ['wide', 'mobile'],
    this.brandMarkRemovable = false,
    required this.quota,
    required this.resolutions,
  });

  factory VideoPlan.fromJson(Map<String, dynamic> json) {
    final selection = json['selection'];
    return VideoPlan(
        available: json['available'] == true,
        fullTrip: VideoScopeFigures.fromJson(json),
        selection: selection is Map
            ? VideoScopeFigures.fromJson(selection.cast<String, dynamic>())
            : null,
        selectionError:
            selection is Map ? VideoScopeError.fromJson(selection['error']) : null,
        bothScopes: json['both_scopes'] == true,
        lengthOptions:
            json.containsKey('days') && json.containsKey('real_time_lengths'),
        overviewOptions: json['overview_options'] == true,
        formats: json['formats'] is List
            ? [for (final f in json['formats'] as List) f.toString()]
            : const [kVideoFormatDefault],
        brandMarkRemovable: json['brand_mark_removable'] == true,
        quota: VideoQuota.fromJson(
            ((json['quota'] as Map?) ?? const {}).cast<String, dynamic>()),
        resolutions: [
          for (final h in (json['resolutions'] as List?) ?? const [])
            (h as num).toInt(),
        ]);
  }

  /// The lengths this server takes: [kVideoLengths], without 10 s on an
  /// older server.
  List<int> get lengths => lengthOptions ? kVideoLengths : _kOlderServerLengths;

  /// The server makes Mobile videos, so the format can be chosen.
  bool get mobileFormat => formats.contains('mobile');
}

/// A 409 `consent_required`: the trip has encrypted activities the server
/// can't draw without their decrypted lines (D2). It also says whether a
/// video could be made at all, so consent is never asked for one that can't.
class VideoConsentRequired {
  final List<int> activityIds;

  /// `bounds_required`: encrypted activities outside the selection whose
  /// box a whole-trip framing needs (VIDEO_OVERVIEW_FRAMING_PLAN D5), in
  /// item order. Empty when none, or from a server that doesn't send it.
  final List<int> boundsIds;
  final String message;

  /// The requester's quota; null when the server didn't send it.
  final VideoQuota? quota;

  /// Whether the server can render; null when it didn't say.
  final bool? available;

  const VideoConsentRequired(this.activityIds, this.message,
      {this.boundsIds = const [], this.quota, this.available});

  /// Parse a 409 consent response, or null for any other failure.
  static VideoConsentRequired? fromApiException(ApiException e) {
    if (e.statusCode != 409) return null;
    try {
      final body = jsonDecode(e.body);
      final detail = body is Map ? body['detail'] : null;
      if (detail is! Map || detail['code'] != 'consent_required') return null;
      return VideoConsentRequired(
        [
          for (final id in (detail['consent_required'] as List?) ?? const [])
            (id as num).toInt(),
        ],
        detail['message'] as String? ?? '',
        boundsIds: [
          for (final id in (detail['bounds_required'] as List?) ?? const [])
            (id as num).toInt(),
        ],
        quota: detail['quota'] is Map
            ? VideoQuota.fromJson(
                (detail['quota'] as Map).cast<String, dynamic>())
            : null,
        available: detail['available'] is bool
            ? detail['available'] as bool
            : null,
      );
    } catch (_) {
      return null;
    }
  }
}

/// A preview's 429 (docs/plans/VIDEO_PREVIEW_PLAN.md, D6): too many previews in
/// the last hour. The wait is read from the body's `retry_after_s`, since a
/// web app on another origin can't read the `Retry-After` header.
class VideoPreviewRateLimited {
  /// Seconds until a preview may be asked for again; null when not sent.
  final int? retryAfterS;

  const VideoPreviewRateLimited({this.retryAfterS});

  /// Parse a 429, or null for any other failure.
  static VideoPreviewRateLimited? fromApiException(ApiException e) {
    if (e.statusCode != 429) return null;
    try {
      final body = jsonDecode(e.body);
      final detail = body is Map ? body['detail'] : null;
      final s = detail is Map ? detail['retry_after_s'] : null;
      return VideoPreviewRateLimited(
          retryAfterS: s is num ? s.ceil() : null);
    } catch (_) {
      return const VideoPreviewRateLimited();
    }
  }
}

/// `JobStatusOut`.
class VideoJobStatus {
  /// 'pending' | 'running' | 'done' | 'failed' | 'expired'.
  final String status;
  final String? stage;

  /// 0.0 – 1.0.
  final double progress;

  /// Set when failed. Internal detail — not for the user, like the poster's.
  final String? errorMessage;

  /// When a done video is deleted, seconds since the epoch.
  final double? expiresAt;

  const VideoJobStatus({
    required this.status,
    this.stage,
    this.progress = 0,
    this.errorMessage,
    this.expiresAt,
  });

  factory VideoJobStatus.fromJson(Map<String, dynamic> json) => VideoJobStatus(
        status: json['status'] as String,
        stage: json['stage'] as String?,
        progress: (json['progress'] as num?)?.toDouble() ?? 0,
        errorMessage: json['error_message'] as String?,
        expiresAt: (json['expires_at'] as num?)?.toDouble(),
      );

  bool get isDone => status == 'done';
  bool get isFailed => status == 'failed';
  bool get isExpired => status == 'expired';
  bool get isTerminal => isDone || isFailed || isExpired;
}

/// The box of a trip's encrypted activities outside the selection, in
/// degrees (VIDEO_OVERVIEW_FRAMING_PLAN D5): longitudes unwrapped, so
/// `west <= east`, and at most one world wide. Built on the device by
/// [tripBoundsOf]; these four numbers are all that is sent.
class TripBounds {
  final double west;
  final double south;
  final double east;
  final double north;

  const TripBounds(
      {required this.west,
      required this.south,
      required this.east,
      required this.north});

  Map<String, double> toJson() =>
      {'west': west, 'south': south, 'east': east, 'north': north};
}

/// The [TripBounds] of every point of [polylines] (Google-encoded), taken
/// in order; null when they hold no point. Each longitude is shifted by a
/// multiple of 360° to lie within 180° of the one before it, the rule of
/// the server's `unwrap_lons`, so a line crossing ±180° stays narrow. A box
/// wider than one world (a round-the-world trip) is clamped to
/// `east = west + 360` (D5): the server refuses anything wider.
TripBounds? tripBoundsOf(List<String> polylines) {
  double? prev, west, south, east, north;
  for (final line in polylines) {
    for (final p in decodePolyline(line)) {
      var lon = p.lon;
      if (prev != null) lon -= 360.0 * ((lon - prev) / 360.0).round();
      prev = lon;
      west = west == null ? lon : math.min(west, lon);
      east = east == null ? lon : math.max(east, lon);
      south = south == null ? p.lat : math.min(south, p.lat);
      north = north == null ? p.lat : math.max(north, p.lat);
    }
  }
  if (west == null) return null;
  return TripBounds(
      west: west,
      south: south!,
      east: math.min(east!, west + 360.0),
      north: north!);
}

/// Consent geometry on the wire: JSON keys are strings, the server reads
/// them back as activity ids.
Map<String, String> _geometryJson(Map<int, String> geometry) =>
    {for (final e in geometry.entries) e.key.toString(): e.value};

/// The pacing and scope fields of a create or preview body
/// (VIDEO_LENGTH_OPTIONS_PLAN D3, D7), sent only when chosen: real-time
/// pacing when [secondsPerDay] is set, a selection when [days] is; and a
/// selection's overview options (VIDEO_OVERVIEW_FRAMING_PLAN D1, D5), each
/// only when set and not the default. A plan body takes only the pacing.
Map<String, Object> _optionsJson(
  double? secondsPerDay,
  List<String>? days, {
  String? overviewFraming,
  String? overviewContext,
  TripBounds? tripBounds,
}) =>
    {
      if (secondsPerDay != null) ...{
        'pacing': 'per_day',
        'seconds_per_day': secondsPerDay,
      },
      'days': ?days,
      if (overviewFraming != null && overviewFraming != 'selection')
        'overview_framing': overviewFraming,
      if (overviewContext != null && overviewContext != 'none')
        'overview_context': overviewContext,
      if (tripBounds != null) 'trip_bounds': tripBounds.toJson(),
    };

/// Plans a video of [lengthS] seconds with the [camera] mode. [geometry] is
/// the consent geometry, sent only once the user agreed to it. With
/// [selectionDays] (YYYY-MM-DD) the plan answers for those days too, as
/// [VideoPlan.selection] (VIDEO_PLAN_ONCE_PLAN D1); a plan never sends
/// `days`. [secondsPerDay] asks for real-time pacing; the plan answers for
/// both pacings either way. No overview option or trip box is sent: the
/// plan doesn't depend on them (D2). [format] is sent only when set: to a
/// server that lists it (MOBILE_VIDEO_FORMAT_PLAN D1).
Future<VideoPlan> fetchVideoPlan({
  required ProjectRef ref,
  int lengthS = 60,
  String camera = kVideoCameraDefault,
  double? secondsPerDay,
  List<String>? selectionDays,
  String? format,
  Map<int, String>? geometry,
  ApiClient? client,
}) async {
  final result = await (client ?? api).post(
    ref.path('/video/plan'),
    {
      'length_s': lengthS,
      'camera': camera,
      'format': ?format,
      ..._optionsJson(secondsPerDay, null),
      'selection_days': ?selectionDays,
      if (geometry != null) 'decrypted_geometry': _geometryJson(geometry),
    },
    timeout: _kPlanTimeout,
  ) as Map<String, dynamic>;
  return VideoPlan.fromJson(result);
}

/// Starts a render and returns its job id. With [secondsPerDay] the video is
/// real-time and the server computes its length ([lengthS] is then
/// ignored); with [days] it shows those days only. [height] is the
/// resolution tier, the frame's short side; [format] as for [fetchVideoPlan].
/// [brandMark] false sends `brand_mark: false`; true sends nothing (the
/// server's default), here and in [createVideoPreview].
Future<int> createVideoJob({
  required ProjectRef ref,
  required int lengthS,
  required int height,
  String camera = kVideoCameraDefault,
  double? secondsPerDay,
  List<String>? days,
  String? overviewFraming,
  String? overviewContext,
  TripBounds? tripBounds,
  String? format,
  bool brandMark = true,
  Map<int, String>? geometry,
  ApiClient? client,
}) async {
  final result = await (client ?? api).post(
    ref.path('/video'),
    {
      'length_s': lengthS,
      'height': height,
      'camera': camera,
      'format': ?format,
      if (!brandMark) 'brand_mark': false,
      ..._optionsJson(secondsPerDay, days,
          overviewFraming: overviewFraming,
          overviewContext: overviewContext,
          tripBounds: tripBounds),
      if (geometry != null) 'decrypted_geometry': _geometryJson(geometry),
    },
    timeout: _kPlanTimeout,
  ) as Map<String, dynamic>;
  return (result['job_id'] as num).toInt();
}

/// Starts a low-resolution preview of the video these settings would make
/// (docs/plans/VIDEO_PREVIEW_PLAN.md) and returns its job id. [height] is the
/// resolution of that video, which the preview frames like. [secondsPerDay]
/// [days] and [format] as for [createVideoJob].
Future<int> createVideoPreview({
  required ProjectRef ref,
  required int lengthS,
  required int height,
  String camera = kVideoCameraDefault,
  double? secondsPerDay,
  List<String>? days,
  String? overviewFraming,
  String? overviewContext,
  TripBounds? tripBounds,
  String? format,
  bool brandMark = true,
  Map<int, String>? geometry,
  ApiClient? client,
}) async {
  final result = await (client ?? api).post(
    ref.path('/video/preview'),
    {
      'length_s': lengthS,
      'height': height,
      'camera': camera,
      'format': ?format,
      if (!brandMark) 'brand_mark': false,
      ..._optionsJson(secondsPerDay, days,
          overviewFraming: overviewFraming,
          overviewContext: overviewContext,
          tripBounds: tripBounds),
      if (geometry != null) 'decrypted_geometry': _geometryJson(geometry),
    },
    timeout: _kPlanTimeout,
  ) as Map<String, dynamic>;
  return (result['job_id'] as num).toInt();
}

Future<VideoJobStatus> fetchVideoPreviewStatus({
  required ProjectRef ref,
  required int jobId,
  ApiClient? client,
}) async {
  final result = await (client ?? api).get(ref.path('/video/preview/$jobId'))
      as Map<String, dynamic>;
  return VideoJobStatus.fromJson(result);
}

/// The animated WebP of a done preview.
Future<Uint8List> fetchVideoPreviewBytes({
  required ProjectRef ref,
  required int jobId,
  ApiClient? client,
}) async {
  final res =
      await (client ?? api).getRaw(ref.path('/video/preview/$jobId/bytes'));
  return res.bodyBytes;
}

Future<VideoJobStatus> fetchVideoJobStatus({
  required ProjectRef ref,
  required int jobId,
  ApiClient? client,
}) async {
  final result = await (client ?? api).get(ref.path('/video/$jobId'))
      as Map<String, dynamic>;
  return VideoJobStatus.fromJson(result);
}

/// The MP4 of a done job, for a signed-in user.
Future<http.Response> downloadVideoJob({
  required ProjectRef ref,
  required int jobId,
  ApiClient? client,
}) =>
    (client ?? api)
        .getRaw(ref.path('/video/$jobId/download'), timeout: _kDownloadTimeout);

/// Status by the emailed download token; needs no session.
Future<VideoJobStatus> fetchVideoStatusByToken({
  required String token,
  ApiClient? client,
}) async {
  final result =
      await (client ?? api).get('/api/video/${Uri.encodeComponent(token)}')
          as Map<String, dynamic>;
  return VideoJobStatus.fromJson(result);
}

/// Absolute URL of the MP4 for [token]. The token is the credential, so the
/// browser or player can fetch it directly and stream it with range requests.
/// An empty base URL means same origin (the web build), resolved against the
/// page so the browser gets an absolute URL.
Uri videoDownloadUrl(String token, {ApiClient? client}) {
  final base = (client ?? api).baseUrl;
  final path = '/api/video/${Uri.encodeComponent(token)}/download';
  return base.isEmpty ? Uri.base.resolve(path) : Uri.parse('$base$path');
}
