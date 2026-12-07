/// Base HTTP client for the TraxJourney REST API.
///
/// Stores the JWT returned by /api/auth/token or /api/auth/google
/// and attaches it as a Bearer token on every request.
library;

import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

// Empty string → relative URLs (same origin, production).
// Override at build time: --dart-define=API_BASE_URL=http://localhost:8000
const _kApiBaseUrl = String.fromEnvironment('API_BASE_URL');

class ApiClient {
  final String baseUrl;
  final http.Client _client;
  String? _token;

  // httpClient is injectable so tests can supply a MockClient
  // (package:http/testing.dart); production uses the default.
  ApiClient({this.baseUrl = _kApiBaseUrl, http.Client? httpClient})
      : _client = httpClient ?? http.Client();

  /// Called when the server says the session this device holds has ended
  /// (issue #693): a 401 carrying `WWW-Authenticate: Bearer
  /// error="invalid_token"`, which the server sends for an expired, malformed
  /// or revoked token — a password reset or change elsewhere revokes them all.
  /// `AuthNotifier` sets it and ends the session.
  ///
  /// Only for a request that carried the token the client still holds. A
  /// request sent without one says nothing about a session, and one sent with
  /// an older token (before a sign-in, or before change-password stored the
  /// new one) says nothing about the current session. That also makes several
  /// requests failing together fire it once, as soon as the handler clears
  /// the token. Any other 401, such as Polarsteps refusing its own login, is
  /// an ordinary error. The request throws [ApiException] either way.
  void Function()? onSessionEnded;

  void setToken(String token) => _token = token;
  void clearToken() => _token = null;
  bool get isAuthenticated => _token != null;

  /// The current JWT, for reading its claims (AuthNotifier's expiry check).
  /// Never build a request header from it: send through this class, or use
  /// [authorization] and [checkResponse]. The guard test
  /// test/api/token_stays_in_api_client_test.dart enforces it (issue #703).
  String? get rawSessionToken => _token;

  /// The signed-in account's user id, from the token's `sub` claim, or null
  /// with no token or one that does not parse. Not verified — the server does
  /// that on every request; this only says whose session the device holds.
  ///
  /// Read from the token because it is there the moment a session is
  /// restored, offline included — which is also where `User.restored` takes
  /// its id from until /api/auth/me answers (issue #418).
  int? get tokenUserId {
    final parts = _token?.split('.');
    if (parts == null || parts.length != 3) return null;
    try {
      final payload = jsonDecode(
          utf8.decode(base64Url.decode(base64Url.normalize(parts[1]))));
      final sub = payload is Map ? payload['sub'] : null;
      return sub == null ? null : int.tryParse(sub.toString());
    } catch (_) {
      return null;
    }
  }

  Map<String, String> _headersFor(String? token) => {
    'Content-Type': 'application/json',
    if (token != null) 'Authorization': 'Bearer $token',
  };

  /// Fires [onSessionEnded] when [res] ends the session [sentToken] belongs
  /// to and that session is still the device's (see there).
  void _checkSessionEnded(http.Response res, String? sentToken) =>
      checkResponse(res.statusCode, res.headers, sentToken);

  /// The headers that authenticate a request, and the token they carry (null,
  /// with no headers, when signed out).
  ///
  /// Only for a request this class cannot send itself: the web trip upload,
  /// which `fetch`es the browser's own `File` (issue #703). Hand its answer to
  /// [checkResponse] with the token returned here. Every other request goes
  /// through [send] or the methods above, which do both.
  ({Map<String, String> headers, String? token}) authorization() {
    final token = _token;
    return (
      headers: {if (token != null) 'Authorization': 'Bearer $token'},
      token: token,
    );
  }

  /// The session check every request here runs on its answer, for a request
  /// sent with [authorization]'s headers: fires [onSessionEnded] when a 401
  /// whose [headers] (lower-cased keys, as `package:http` gives them) carry
  /// the `invalid_token` challenge answers a request sent with [sentToken],
  /// and that token is still the device's.
  void checkResponse(
      int statusCode, Map<String, String> headers, String? sentToken) {
    if (statusCode != 401 || sentToken == null || sentToken != _token) {
      return;
    }
    final challenge = headers['www-authenticate'] ?? '';
    if (_invalidTokenChallenge.hasMatch(challenge)) onSessionEnded?.call();
  }

  /// Whether [url] is this API's, so a request to it may carry the token: the
  /// same scheme, host and port as [baseUrl], or, when [baseUrl] is '' (the
  /// production web build, same origin), no scheme and no host at all.
  ///
  /// The token must never reach another host (issue #703), so [send] asserts
  /// this and, in a release build, sends a foreign request without the token.
  bool isOwnApiUrl(Uri url) {
    if (baseUrl.isEmpty) return !url.hasScheme && !url.hasAuthority;
    final base = Uri.parse(baseUrl);
    return url.scheme == base.scheme &&
        url.host == base.host &&
        url.port == base.port;
  }

  /// Sends a request the caller built — a multipart upload, say — with the
  /// current token as its `Authorization` header, replacing any the caller
  /// set, and runs the session check on the answer (issue #703).
  ///
  /// Returns the response whatever its status: callers keep their own
  /// handling of refusals. Only a failure to reach the server throws. No
  /// [timeout] means none: an upload on a slow uplink may take minutes.
  ///
  /// [request]'s URL must be this API's ([isOwnApiUrl]).
  Future<http.Response> send(http.BaseRequest request,
      {Duration? timeout}) async {
    final own = isOwnApiUrl(request.url);
    assert(own, 'ApiClient.send to ${request.url}, outside "$baseUrl"');
    final token = own ? _token : null;
    request.headers
        .removeWhere((name, _) => name.toLowerCase() == 'authorization');
    if (token != null) request.headers['Authorization'] = 'Bearer $token';
    Future<http.Response> exchange() async =>
        http.Response.fromStream(await _client.send(request));
    final res =
        await (timeout == null ? exchange() : exchange().timeout(timeout));
    checkResponse(res.statusCode, res.headers, token);
    return res;
  }

  static final _invalidTokenChallenge =
      RegExp(r'error\s*=\s*"?invalid_token"?', caseSensitive: false);

  static const _kDefaultTimeout = Duration(seconds: 30);

  Future<dynamic> get(String path, {Duration timeout = _kDefaultTimeout}) async {
    final token = _token;
    final res = await _client
        .get(Uri.parse('$baseUrl$path'), headers: _headersFor(token))
        .timeout(timeout);
    return _handle(res, token);
  }

  /// GET a JSON endpoint and return its **undecoded** UTF-8 bytes.
  ///
  /// The counterpart to [get] for payloads big enough that decoding them on
  /// the calling isolate drops frames — the full-res geo and the ~12 MB
  /// project details (issue #292). Callers hand the bytes to
  /// `heavy_decode.dart`, which parses them on a worker isolate.
  ///
  /// Error bodies deliberately stay on the string path: they are small, and
  /// [ApiException] carries the text.
  Future<Uint8List> getBytes(String path,
          {Duration timeout = _kDefaultTimeout}) async =>
      (await getBytesWithHeaders(path, timeout: timeout)).bytes;

  /// [getBytes], also returning the response headers (lower-cased keys, as
  /// `package:http` gives them). The simplified-geometry fetches read
  /// `Server-Timing` and `X-Cache` from them (issue #401).
  Future<({Uint8List bytes, Map<String, String> headers})> getBytesWithHeaders(
      String path,
      {Duration timeout = _kDefaultTimeout}) async {
    final token = _token;
    final res = await _client
        .get(Uri.parse('$baseUrl$path'), headers: _headersFor(token))
        .timeout(timeout);
    if (res.statusCode >= 200 && res.statusCode < 300) {
      return (bytes: res.bodyBytes, headers: res.headers);
    }
    _checkSessionEnded(res, token);
    throw ApiException(res.statusCode, res.body,
        location: res.headers['location']);
  }

  Future<dynamic> post(
    String path,
    Map<String, dynamic> body, {
    Duration timeout = _kDefaultTimeout,
  }) async {
    final token = _token;
    final res = await _client
        .post(
          Uri.parse('$baseUrl$path'),
          headers: _headersFor(token),
          body: jsonEncode(body),
        )
        .timeout(timeout);
    return _handle(res, token);
  }

  Future<dynamic> put(String path, Map<String, dynamic> body, {Duration timeout = _kDefaultTimeout}) async {
    final token = _token;
    final res = await _client
        .put(
          Uri.parse('$baseUrl$path'),
          headers: _headersFor(token),
          body: jsonEncode(body),
        )
        .timeout(timeout);
    return _handle(res, token);
  }

  Future<dynamic> patch(String path, Map<String, dynamic> body, {Duration timeout = _kDefaultTimeout}) async {
    final token = _token;
    final res = await _client
        .patch(
          Uri.parse('$baseUrl$path'),
          headers: _headersFor(token),
          body: jsonEncode(body),
        )
        .timeout(timeout);
    return _handle(res, token);
  }

  Future<dynamic> delete(String path, {Duration timeout = _kDefaultTimeout}) async {
    final token = _token;
    final res = await _client
        .delete(Uri.parse('$baseUrl$path'), headers: _headersFor(token))
        .timeout(timeout);
    return _handle(res, token);
  }

  /// Binary downloads (e.g. full-res photos) can legitimately take longer
  /// than the 30s JSON default, so [getRaw] uses the same generous budget as
  /// the other heavy project endpoints (see project_service.dart's
  /// _kLoadTimeout) instead of hanging indefinitely.
  static const _kRawTimeout = Duration(seconds: 60);

  /// Fetch a binary resource and return the raw response.
  /// Use this for file downloads where the body is not JSON.
  Future<http.Response> getRaw(String path, {Duration timeout = _kRawTimeout}) async {
    final token = _token;
    final res = await _client
        .get(Uri.parse('$baseUrl$path'), headers: _headersFor(token))
        .timeout(timeout);
    if (res.statusCode >= 200 && res.statusCode < 300) return res;
    _checkSessionEnded(res, token);
    throw ApiException(res.statusCode, res.body);
  }

  /// POST a JSON body and return the raw response (binary, e.g. an image) —
  /// the POST counterpart to [getRaw] for endpoints that return bytes rather
  /// than JSON (e.g. the poster layout preview).
  Future<http.Response> postRaw(
    String path,
    Map<String, dynamic> body, {
    Duration timeout = _kDefaultTimeout,
  }) async {
    final token = _token;
    final res = await _client
        .post(
          Uri.parse('$baseUrl$path'),
          headers: _headersFor(token),
          body: jsonEncode(body),
        )
        .timeout(timeout);
    if (res.statusCode >= 200 && res.statusCode < 300) return res;
    _checkSessionEnded(res, token);
    throw ApiException(res.statusCode, res.body);
  }

  dynamic _handle(http.Response res, String? sentToken) {
    if (res.statusCode >= 200 && res.statusCode < 300) {
      if (res.body.isEmpty) return null;
      return jsonDecode(res.body);
    }
    _checkSessionEnded(res, sentToken);
    throw ApiException(res.statusCode, res.body,
        location: res.headers['location']);
  }
}

/// The server's human-readable `detail` from an error response [body], or the
/// body itself when it carries none (not JSON, or a `detail` that is not a
/// string, e.g. a validation error list).
///
/// Parsed as JSON rather than matched with a regex: a message containing an
/// escaped quote or non-ASCII text used to come out cut short (issue #429).
String apiErrorDetail(String body) {
  try {
    final decoded = jsonDecode(body);
    if (decoded is Map && decoded['detail'] is String) {
      return decoded['detail'] as String;
    }
  } on FormatException {
    // Not JSON — a proxy error page, say. Show it as it came.
  }
  return body;
}

/// The reason in a FastAPI validation error body (422), or null if [body] is
/// not one.
///
/// A field validator's refusal arrives as a `detail` list whose first item's
/// `msg` is "Value error, " plus the reason.
String? validationErrorMessage(String body) {
  try {
    final decoded = jsonDecode(body);
    if (decoded is Map && decoded['detail'] is List) {
      final first = (decoded['detail'] as List).firstOrNull;
      if (first is Map && first['msg'] is String) {
        return (first['msg'] as String).replaceFirst('Value error, ', '');
      }
    }
  } on FormatException {
    // Not JSON: not a validation error.
  }
  return null;
}

/// What the server said about the failure [e], or null when it said nothing
/// readable: [e] is not an [ApiException], or its body has neither a string
/// `detail` nor a validation error.
///
/// For callers with their own fallbacks (a proxy's bare 413, an HTML error
/// page); everyone else wants [apiErrorMessage].
String? apiErrorReason(Object e) {
  if (e is! ApiException) return null;
  try {
    final decoded = jsonDecode(e.body);
    if (decoded is Map && decoded['detail'] is String) {
      return decoded['detail'] as String;
    }
  } on FormatException {
    // Not JSON — nothing the server meant for the reader.
  }
  return validationErrorMessage(e.body);
}

/// The message to show for the failure [e]: what the server said
/// ([apiErrorReason]), or else the exception's own text.
///
/// The one way screens and notifiers read an error (issue #480). A regex on
/// `"detail"` stopped at the first escaped quote and lost validation errors.
String apiErrorMessage(Object e) =>
    apiErrorReason(e) ?? e.toString().replaceFirst('Exception: ', '');

class ApiException implements Exception {
  final int statusCode;
  final String body;

  /// The `Location` header, when the server responded with a redirect
  /// (3xx). Redirects reach here as errors rather than being followed
  /// transparently to a JSON response, which usually means the configured
  /// server URL uses the wrong scheme (http vs https) or host.
  final String? location;

  ApiException(this.statusCode, this.body, {this.location});

  @override
  String toString() {
    if (statusCode >= 300 && statusCode < 400 && location != null) {
      return 'ApiException($statusCode): server redirected to $location — '
          'check your server URL is correct (e.g. http vs https)';
    }
    return 'ApiException($statusCode): $body';
  }
}

/// Singleton instance shared across the app. Mutable (not `final`) so
/// main() can swap in a self-hosted server override, read from
/// core/server_config.dart, once at startup before runApp — every call
/// site just reads `api` dynamically, so reassigning it there is enough.
ApiClient api = ApiClient();
