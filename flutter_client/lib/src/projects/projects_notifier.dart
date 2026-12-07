import 'dart:convert';

import 'package:flutter/foundation.dart' show ChangeNotifier;

import '../api/client.dart';
import '../billing/billing_service.dart';
import '../core/project_ref.dart';
import 'project_file.dart';
import 'projects_service.dart';
import 'upload/trip_file.dart';
import 'upload/trip_file_io.dart'
    if (dart.library.js_interop) 'upload/trip_file_web.dart' as platform;

/// What to do when an imported trip's name is already taken (issue #452).
enum ImportConflictChoice {
  /// Import as a new trip under the first free `<name> (n)`.
  keepBoth('copy'),

  /// Overwrite the existing trip's content with the file's.
  replace('replace');

  const ImportConflictChoice(this.queryValue);

  /// The server's `on_conflict` value.
  final String queryValue;
}

class ProjectsNotifier extends ChangeNotifier {
  final ProjectsService _service;
  final TripFileUploader _uploader;

  List<Map<String, dynamic>> _projects = [];
  bool _isLoading = false;
  String? _error;
  QuotaError? _quotaError;
  String? _nameConflict;

  /// [uploader] sends imported files; the platform's streaming one by default.
  ProjectsNotifier(this._service, {TripFileUploader? uploader})
      : _uploader = uploader ?? platform.platformTripFileUploader();

  List<Map<String, dynamic>> get projects => List.unmodifiable(_projects);
  bool get isLoading => _isLoading;
  String? get error => _error;

  /// Set when the last action was refused by a plan limit (402, issue #121).
  /// The screen turns this into an upgrade prompt instead of an error message.
  QuotaError? get quotaError => _quotaError;

  void clearQuotaError() {
    _quotaError = null;
  }

  /// The trip name the last import was refused for because the user already
  /// has a trip called that (409 `name_conflict`, issue #452). Not an error:
  /// the screen asks whether to keep both or replace, and imports again.
  String? get nameConflict => _nameConflict;

  void clearNameConflict() {
    _nameConflict = null;
  }

  /// Called by [ChangeNotifierProxyProvider] whenever [AuthNotifier] changes.
  void onAuthChanged(bool isLoggedIn) {
    if (isLoggedIn) {
      load();
    } else {
      _projects = [];
      _error = null;
      notifyListeners();
    }
  }

  Future<void> load() async {
    _isLoading = true;
    _error = null;
    notifyListeners();
    try {
      _projects = await _service.list();
    } on Exception catch (e) {
      _error = _msg(e);
    } finally {
      _isLoading = false;
      notifyListeners();
    }
  }

  Future<void> delete(ProjectRef trip) async {
    _isLoading = true;
    _error = null;
    notifyListeners();
    try {
      await _service.delete(trip.id);
      _projects = _projects.where((p) => p['trip_id'] != trip.id).toList();
    } on Exception catch (e) {
      _error = _msg(e);
    } finally {
      _isLoading = false;
      notifyListeners();
    }
  }

  /// Creates a trip called [name] and returns it, addressed by the id the
  /// server answered with (#681 D12) — or null on failure ([error] says why).
  Future<ProjectRef?> create(String name) async {
    if (name.trim().isEmpty) return null;
    _isLoading = true;
    _error = null;
    _quotaError = null;
    notifyListeners();
    try {
      final project = await _service.create(name.trim());
      _projects = [..._projects, project];
      return project.ref.copyWith(role: 'owner');
    } on Exception catch (e) {
      _quotaError = _quota(e);
      _error = _msg(e);
      return null;
    } finally {
      _isLoading = false;
      notifyListeners();
    }
  }

  /// Step 1 of import: open file picker and return the picked file (a handle,
  /// never its bytes), the suggested name and the file's extension (`traxj`
  /// or `zip`, lower case).
  /// Returns null if the user cancels or on error (sets [error] on failure),
  /// including a file over its type's import limit, refused unread.
  Future<({TripFile file, String defaultName, String extension})?>
      pickProjectFile() async {
    _error = null;
    notifyListeners();
    try {
      final picked = await platform
          .pickTripFile([kProjectFileExtension, kProjectZipExtension]);
      if (picked == null) return null;
      final rawName = picked.name;
      final lower = rawName.toLowerCase();
      // The extension filter is only a hint on web ("All files" bypasses it)
      // and the upload keeps the extension to pick the route, so any other
      // file would otherwise import as a project named after its suffix.
      final extension = [kProjectFileExtension, kProjectZipExtension]
          .where((e) => lower.endsWith('.$e') && rawName.length > e.length + 1)
          .firstOrNull;
      if (extension == null) {
        _error = 'Choose a .$kProjectFileExtension or .$kProjectZipExtension '
            'file.';
        notifyListeners();
        return null;
      }
      // The server would refuse it only once the whole file was sent.
      if (picked.size > _importLimitBytes(extension)) {
        _error = _tooLarge(extension);
        notifyListeners();
        return null;
      }
      final defaultName =
          rawName.substring(0, rawName.length - extension.length - 1);
      return (file: picked, defaultName: defaultName, extension: extension);
    } on Exception catch (e) {
      _error = _msg(e);
      notifyListeners();
      return null;
    }
  }

  /// Step 2 of import: upload [file] as project [name], streamed from the
  /// handle on every call, so a retry after a name conflict sends it again.
  /// A `zip` [extension] goes to `/import-zip`, a `traxj` one (the default)
  /// to `/import`. A proxy's bare 413 names the
  /// file type's cap only when [extension] is given.
  /// Returns the imported trip's id on success (#681 D12), null on failure —
  /// or when the name is taken and no [onConflict] was given, in which case
  /// [nameConflict] holds it.
  Future<String?> uploadProjectFile({
    required TripFile file,
    required String name,
    String? extension,
    ImportConflictChoice? onConflict,
  }) async {
    _isLoading = true;
    _error = null;
    _quotaError = null;
    _nameConflict = null;
    notifyListeners();
    try {
      final data = await _uploadFile(
          file: file,
          filename: '$name.${extension ?? kProjectFileExtension}',
          onConflict: onConflict);
      await load();
      return data['trip_id'] as String?;
    } on Exception catch (e) {
      _nameConflict = _conflictName(e);
      if (_nameConflict == null) {
        _quotaError = _quota(e);
        _error = _msg(e, extension: extension);
      }
      _isLoading = false;
      notifyListeners();
      return null;
    }
  }

  // ── Upload helpers ────────────────────────────────────────────────────────────

  /// Multipart upload of [file] through the platform's streaming uploader.
  Future<Map<String, dynamic>> _uploadFile({
    required TripFile file,
    required String filename,
    ImportConflictChoice? onConflict,
  }) async {
    final auth = api.authorization();
    final route = filename.toLowerCase().endsWith('.$kProjectZipExtension')
        ? 'import-zip'
        : 'import';
    final url = Uri.parse('${api.baseUrl}/api/projects/$route');
    final res = await _uploader.send(
      url: onConflict == null
          ? url
          : url.replace(queryParameters: {'on_conflict': onConflict.queryValue}),
      headers: auth.headers,
      field: 'file',
      filename: filename,
      file: file,
    );
    api.checkResponse(res.statusCode, res.headers, auth.token);
    if (res.statusCode != 201) {
      throw ApiException(res.statusCode, res.body);
    }
    if (res.body.isEmpty) return {};
    return jsonDecode(res.body) as Map<String, dynamic>;
  }

  void setError(String msg) {
    _error = msg;
    _isLoading = false;
    notifyListeners();
  }

  // ── Error helper ──────────────────────────────────────────────────────────────

  /// [extension] names the import's file type, so a proxy's bare 413 can say
  /// which limit the file broke (the server's caps: 1 GB ZIP, 50 MB .traxj).
  String _msg(Exception e, {String? extension}) {
    final reason = apiErrorReason(e);
    if (reason != null) return reason;
    // A 413 from a proxy in front of the server has no JSON detail (issue #434).
    if (e is ApiException && e.statusCode == 413) return _tooLarge(extension);
    // The server's busy answer, when a proxy or the body drops its detail.
    if (e is ApiException && e.statusCode == 503) {
      return 'Another trip import is in progress. Try again in a minute.';
    }
    return e.toString().replaceFirst('Exception: ', '');
  }

  /// The "too large" message, naming [extension]'s limit when it has one.
  String _tooLarge(String? extension) {
    if (extension == kProjectZipExtension) {
      return 'This file is too large to import. The limit is 1 GB.';
    }
    if (extension == kProjectFileExtension) {
      return 'This file is too large to import. The limit is 50 MB.';
    }
    return 'This file is too large to import.';
  }

  /// The server's upload cap for [extension]: `MAX_ZIP_IMPORT_BYTES` for a
  /// ZIP, `MAX_IMPORT_BYTES` for a .traxj.
  int _importLimitBytes(String extension) => extension == kProjectZipExtension
      ? 1024 * 1024 * 1024
      : 50 * 1024 * 1024;

  /// The taken name of a 409 `name_conflict`, or null for any other failure.
  String? _conflictName(Exception e) {
    if (e is! ApiException || e.statusCode != 409) return null;
    try {
      final body = jsonDecode(e.body);
      if (body is Map && body['code'] == 'name_conflict' && body['name'] is String) {
        return body['name'] as String;
      }
    } on FormatException {
      // Not JSON: an ordinary failure.
    }
    return null;
  }

  /// A plan-limit refusal, or null for any other failure (issue #121).
  QuotaError? _quota(Exception e) =>
      e is ApiException ? QuotaError.fromApiException(e) : null;
}
