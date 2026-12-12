import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../api/client.dart';
import '../billing/billing_service.dart';
import '../core/project_ref.dart';
import '../crypto/encryption.dart';
import '../crypto/encryption_service.dart' show encryptionRefusalMessage;
import 'polarsteps_import_notifier.dart' show endsImportRun;

class SyncImportNotifier extends ChangeNotifier {
  final ApiClient _api;
  final List<Map<String, dynamic>> stravaActivities;
  final List<Map<String, dynamic>> psSteps;

  final Set<dynamic> selectedStravaIds = {};
  final Set<int> selectedPsIds = {};

  bool isImporting = false;
  int importedCount = 0;
  int importTotal = 0;
  String? error;

  /// A plan-limit refusal from the last [importSelected] call, until consumed.
  /// Separate from [error] (issue #192): hitting a quota is not a failure the
  /// user caused, and the dialog should offer an upgrade, not a raw exception.
  QuotaError? quotaError;

  /// Take the pending refusal, clearing it — one 402, one prompt.
  QuotaError? takeQuotaError() {
    final quota = quotaError;
    quotaError = null;
    return quota;
  }

  // apiClient is injectable so tests can supply one backed by a MockClient.
  SyncImportNotifier({
    required this.stravaActivities,
    required this.psSteps,
    ApiClient? apiClient,
  }) : _api = apiClient ?? api {
    // Pre-select everything
    for (final a in stravaActivities) {
      final id = a['id'];
      if (id != null) selectedStravaIds.add(id);
    }
    for (final s in psSteps) {
      final id = s['id'];
      if (id is int) selectedPsIds.add(id);
    }
  }

  int get selectedCount => selectedStravaIds.length + selectedPsIds.length;

  // ── Strava selection ───────────────────────────────────────────────────────

  void toggleStrava(dynamic id) {
    if (selectedStravaIds.contains(id)) {
      selectedStravaIds.remove(id);
    } else {
      selectedStravaIds.add(id);
    }
    notifyListeners();
  }

  void selectAllStrava() {
    for (final a in stravaActivities) {
      final id = a['id'];
      if (id != null) selectedStravaIds.add(id);
    }
    notifyListeners();
  }

  void clearStrava() {
    selectedStravaIds.clear();
    notifyListeners();
  }

  // ── Polarsteps selection ───────────────────────────────────────────────────

  void togglePs(int id) {
    if (selectedPsIds.contains(id)) {
      selectedPsIds.remove(id);
    } else {
      selectedPsIds.add(id);
    }
    notifyListeners();
  }

  void selectAllPs() {
    for (final s in psSteps) {
      final id = s['id'];
      if (id is int) selectedPsIds.add(id);
    }
    notifyListeners();
  }

  void clearPs() {
    selectedPsIds.clear();
    notifyListeners();
  }

  // ── Import ─────────────────────────────────────────────────────────────────

  Future<int> importSelected(ProjectRef ref) async {
    final stravaToImport = stravaActivities
        .where((a) => selectedStravaIds.contains(a['id']))
        .toList();
    final psToImport = psSteps
        .where((s) => selectedPsIds.contains(s['id'] as int?))
        .toList();

    if (stravaToImport.isEmpty && psToImport.isEmpty) return 0;

    // Polarsteps memory text is encrypted when the user owns the trip and the
    // account is encrypted (#505); while the key is locked, an import with
    // steps doesn't start (#506). Strava activities alone need no key.
    // Ownership comes from the server (#681 D9b): the dialog's ref may be
    // built from the URL, which carries no owner. Only steps need it.
    var owned = false;
    if (psToImport.isNotEmpty) {
      try {
        owned = await _ownsTrip(ref);
      } on Exception catch (e) {
        error = _readableReason(e);
        notifyListeners();
        return 0;
      }
    }
    final blocked = owned && psToImport.isNotEmpty
        ? encryption.writeBlockedMessage
        : null;
    if (blocked != null) {
      error = blocked;
      notifyListeners();
      return 0;
    }

    isImporting = true;
    importedCount = 0;
    importTotal = stravaToImport.length + psToImport.length;
    error = null;
    quotaError = null;
    _stopped = false;
    notifyListeners();

    int created = 0;
    try {
      // ── Strava: one batch POST ─────────────────────────────────────────
      if (stravaToImport.isNotEmpty) {
        try {
          final result = await _api.post(
            ref.path('/activities'),
            {'activities': stravaToImport},
          ) as Map<String, dynamic>;
          created += (result['added'] as int?) ?? 0;
        } on ApiException catch (e) {
          final quota = QuotaError.fromApiException(e);
          if (quota != null) {
            _recordRefusal(quota);
          } else {
            error = _readableReason(e);
          }
        } on Exception catch (e) {
          error = _readableReason(e);
        }
        importedCount += stravaToImport.length;
        notifyListeners();
      }

      // ── Polarsteps: sequential (memory + photos per step) ─────────────
      for (final step in psToImport) {
        // An account-level refusal ends the run (#716, Decision 6): the next
        // step would be refused too.
        if (_stopped) break;
        final date = step['date'] as String?;
        if (date == null) {
          importedCount++;
          notifyListeners();
          continue;
        }

        final name = (step['name'] as String?)?.isNotEmpty == true
            ? step['name'] as String
            : null;
        final description = step['description'] as String?;
        final lat = (step['lat'] as num?)?.toDouble();
        final lon = (step['lon'] as num?)?.toDouble();
        // The step's id ties the memory to its Polarsteps step (#728), as the
        // import screen does: the steps listing then knows the memory, so its
        // photos can be re-synced, and importing the step again creates no
        // second memory.
        final stepId = step['id'] as int?;

        try {
          final encName = owned ? await encryption.protect(name) : name;
          final encDescription =
              owned ? await encryption.protect(description) : description;
          final result = await _api.post('/api/memories/', {
            'trip_id': ref.id,
            'date': date,
            'geo_mode': (lat != null && lon != null) ? 'custom' : 'start_of_day',
            'name': ?encName,
            'description': ?encDescription,
            'lat': ?lat,
            'lon': ?lon,
            'polarsteps_step_id': ?stepId,
          }) as Map<String, dynamic>;

          final memId = result['id']?.toString();
          if (memId != null) {
            final photos =
                (step['photos'] as List?)?.cast<Map<String, dynamic>>() ?? [];
            for (final photo in photos) {
              // The memory is made; its remaining photos would be refused.
              if (_stopped) break;
              final url = photo['url'] as String?;
              if (url == null || url.isEmpty) continue;
              try {
                await _uploadPhotoFromUrl(memId, url);
              } catch (_) {
                // Non-fatal
              }
            }
          }
          created++;
        } on Exception catch (e) {
          final quota =
              e is ApiException ? QuotaError.fromApiException(e) : null;
          if (quota != null) {
            _recordRefusal(quota);
          } else {
            error = _readableReason(e);
          }
        }

        importedCount++;
        notifyListeners();
      }
    } finally {
      isImporting = false;
      notifyListeners();
    }
    return created;
  }

  /// The run met an account-level refusal (#716): nothing further starts.
  bool _stopped = false;

  /// Keep a plan refusal for the dialog's sheet: one that ends the run wins
  /// over a `trip_days` one about a single step's date, which does not (#716,
  /// Decision 6; [endsImportRun]).
  void _recordRefusal(QuotaError quota) {
    if (endsImportRun(quota)) {
      if (!_stopped) quotaError = quota;
      _stopped = true;
    } else {
      quotaError ??= quota;
    }
  }

  /// A failure in words, never the exception's own text (#716).
  String _readableReason(Object e) {
    if (e is ApiException) {
      return encryptionRefusalMessage(e.statusCode, e.body) ??
          apiErrorReason(e) ??
          'The server could not do it (error ${e.statusCode}).';
    }
    final text = e.toString();
    if (e is Exception && text.startsWith('Exception: ')) {
      return text.substring('Exception: '.length);
    }
    return 'The server could not be reached.';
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

  Future<void> _uploadPhotoFromUrl(String memId, String photoUrl) async {
    if (!_api.isAuthenticated) return;
    final photoResp = await http.get(Uri.parse(photoUrl));
    if (photoResp.statusCode < 200 || photoResp.statusCode >= 300) return;
    final bytes = photoResp.bodyBytes;
    final filename =
        Uri.parse(photoUrl).pathSegments.lastOrNull ?? 'photo.jpg';
    final uploadUri =
        Uri.parse('${_api.baseUrl}/api/memories/$memId/photos');
    final request = http.MultipartRequest('POST', uploadUri)
      ..files
          .add(http.MultipartFile.fromBytes('file', bytes, filename: filename));
    final res = await _api.send(request);
    // A plan refusal is not lost (#716); any other failure stays non-fatal.
    if (res.statusCode < 200 || res.statusCode >= 300) {
      final quota =
          QuotaError.fromApiException(ApiException(res.statusCode, res.body));
      if (quota != null) _recordRefusal(quota);
    }
  }
}
