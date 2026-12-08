/// Client for the photo-fetch summary (#716, Decision 4 of
/// docs/plans/LIMIT_FEEDBACK_PLAN.md):
///
///   GET /api/projects/{trip_id}/photo-fetches -> [PhotoFetchSummary]
///
/// Photos posted by URL are downloaded by the server in the background. The
/// summary says how many of those are still running (`pending`) and how many
/// a plan left out (`left_out`), for the trip and per memory, and — while the
/// owner's account still lacks room — the refusal that left them out. It is
/// the "have the fetches finished" signal the import screen and the photo
/// polling wait on.
///
/// An older server has no such route and answers 404, which is also what a
/// trip the caller cannot read gives: [fetchPhotoFetchSummary] returns null
/// for both, and callers keep the behaviour they had without it.
library;

import '../billing/billing_service.dart';
import '../core/project_ref.dart';
import 'client.dart';

/// Where a trip's background photo fetches stand.
class PhotoFetchSummary {
  /// Fetches still running.
  final int pending;

  /// Photos a plan left out, kept for thirty days.
  final int leftOut;

  /// The same two counts per memory id, for memories with a non-zero count.
  final Map<String, ({int pending, int leftOut})> memories;

  /// The refusal that left photos out, present while the owner's account
  /// still lacks room for them; null once it has room again.
  final QuotaError? quota;

  const PhotoFetchSummary({
    this.pending = 0,
    this.leftOut = 0,
    this.memories = const {},
    this.quota,
  });

  factory PhotoFetchSummary.fromJson(Map json) {
    int count(Object? v) => (v as num?)?.toInt() ?? 0;
    final memories = <String, ({int pending, int leftOut})>{};
    final raw = json['memories'];
    if (raw is Map) {
      for (final e in raw.entries) {
        final v = e.value;
        if (v is! Map) continue;
        memories[e.key.toString()] =
            (pending: count(v['pending']), leftOut: count(v['left_out']));
      }
    }
    final quota = json['quota'];
    return PhotoFetchSummary(
      pending: count(json['pending']),
      leftOut: count(json['left_out']),
      memories: memories,
      quota: quota is Map ? QuotaError.fromJson(quota) : null,
    );
  }

  /// Ids of the memories that have photos left out.
  Iterable<String> get memoriesWithLeftOut => memories.entries
      .where((e) => e.value.leftOut > 0)
      .map((e) => e.key);
}

/// Read [ref]'s photo-fetch summary through [client]. Null on a 404 (an older
/// server, or a trip the caller cannot read); any other failure throws.
Future<PhotoFetchSummary?> fetchPhotoFetchSummary(
    ApiClient client, ProjectRef ref) async {
  try {
    final body = await client.get(ref.path('/photo-fetches'));
    return PhotoFetchSummary.fromJson(body is Map ? body : const {});
  } on ApiException catch (e) {
    if (e.statusCode == 404) return null;
    rethrow;
  }
}
