import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import '../api/client.dart';
import '../crypto/encryption.dart';
import '../projects/photo_thumb_cache.dart';
import '../projects/project_data_cache.dart';
import '../projects/project_service.dart' show resetInFlightFetches;
import 'auth_service.dart';

// ── User model ─────────────────────────────────────────────────────────────────

class User {
  final String id;
  final String email;
  final String displayName;
  final String avatarUrl;
  final String authProvider; // "local" | "google"
  final bool isAdmin;

  /// Whether the account's email address has been confirmed (issue #110).
  /// Gates sending invite mail and being matched to a pending invite.
  final bool emailVerified;
  final bool passwordChangeRequired;

  const User({
    required this.id,
    required this.email,
    required this.displayName,
    required this.avatarUrl,
    required this.authProvider,
    this.isAdmin = false,
    this.emailVerified = false,
    this.passwordChangeRequired = false,
  });

  /// [map] is a login/register response's `user`, which carries `id`, or
  /// /api/auth/me, which echoes the token's payload and names the account
  /// `sub` (issue #418). Read either: without the fallback a restored
  /// session's id stayed empty, and everything keyed on it was shared by
  /// every account on the device.
  factory User.fromMap(Map<String, dynamic> map) => User(
        id: (map['id'] ?? map['sub'])?.toString() ?? '',
        email: map['email'] as String? ?? '',
        displayName: map['display_name'] as String? ?? '',
        avatarUrl: map['avatar_url'] as String? ?? '',
        authProvider: map['auth_provider'] as String? ?? 'local',
        isAdmin: map['is_admin'] == true,
        emailVerified: map['email_verified'] == true,
        passwordChangeRequired: map['password_change_required'] == true,
      );

  /// The user of a session restored from storage before /api/auth/me has
  /// answered, or when it cannot (offline). Only the id is known: it is read
  /// from the restored token, so whatever is keyed on it (the last-opened
  /// trip, the on-device cache, [ProjectNotifier]'s account check) is this
  /// account's from the first frame, not a shared empty id (issue #418).
  static User get restored => User(
        id: api.tokenUserId?.toString() ?? '',
        email: '',
        displayName: '',
        avatarUrl: '',
        authProvider: 'local',
      );
}

// ── AuthNotifier ───────────────────────────────────────────────────────────────

class AuthNotifier extends ChangeNotifier {
  final AuthService _service;

  User? _user;
  bool _isLoading = false;
  bool _isRestoring = false;
  String? _error;

  /// The client this notifier listens to for a session the server ended
  /// (issue #693): `api` as it was when the notifier was created, which is
  /// after main() has swapped in a self-hosted server's.
  final ApiClient _client;

  /// True while [_onSessionEnded] signs the device out, so several requests
  /// failing together sign out once.
  bool _endingSession = false;

  AuthNotifier(this._service) : _client = api {
    _client.onSessionEnded = _onSessionEnded;
  }

  @override
  void dispose() {
    // Only our own handler: a newer notifier may have replaced it.
    if (_client.onSessionEnded == _onSessionEnded) {
      _client.onSessionEnded = null;
    }
    super.dispose();
  }

  User? get user => _user;
  bool get isLoading => _isLoading;

  /// Keeps [projectDataCache] scoped to whoever is currently signed in —
  /// every codepath that changes [_user] eventually calls [notifyListeners],
  /// so hooking it here covers login/restore/register/profile-refresh
  /// without a separate call at each of those sites. Idempotent/cheap when
  /// the user hasn't actually changed.
  @override
  void notifyListeners() {
    _scopeCache();
    super.notifyListeners();
  }

  /// Scopes [projectDataCache] to the account whose token the session holds
  /// (U5-R1-5, issue #418). The token, not [_user]: a restore that blocks on
  /// /api/auth/me has the token set and no user yet, and a cache scoped to no
  /// one meanwhile keyed that load to user 0, then re-scoped mid-load. While
  /// restoring the token is the session's; otherwise no user is no account.
  void _scopeCache() {
    final signedIn = _user != null || _isRestoring;
    projectDataCache.setCurrentUser(signedIn
        ? api.tokenUserId ?? int.tryParse(_user?.id ?? '')
        : null);
  }

  /// True only while [init] restores a persisted session at app start.
  ///
  /// [isLoading] cannot stand in for this: it is also raised by an interactive
  /// sign-in, and SplashGate keys the brand splash off this flag — it must not
  /// come back over the login form once the app is up.
  bool get isRestoring => _isRestoring;
  String? get error => _error;

  /// Below this much remaining life on a restored token, [init] falls back to
  /// blocking on getMe() to find out for sure whether it's still valid.
  /// Tokens are minted with a 7-day lifetime (see api/deps.py), so this buffer
  /// isn't there to catch near-term revocation — the still-fired background
  /// getMe() below does that within the same session — it's just a guard
  /// against clock skew and the rare relaunch that lands right at expiry.
  static const _kMinTokenLifetime = Duration(minutes: 5);

  /// Restores a persisted session on app start.
  /// Call via `..init()` cascade in Provider `create`.
  Future<void> init() async {
    _isLoading = true;
    _isRestoring = true;
    notifyListeners();
    try {
      final restored = await _service.restoreSession();
      if (restored) {
        _scopeCache(); // the token is set; the cache follows it now

        final token = api.rawSessionToken;
        final expiry = token == null ? null : _jwtExpiry(token);
        final comfortablyValid = expiry != null &&
            expiry.difference(DateTime.now().toUtc()) > _kMinTokenLifetime;
        if (comfortablyValid) {
          // Plenty of life left on the token: trust it locally instead of
          // blocking app start on the network. getMe() still runs in the
          // background (see _refreshMeInBackground) to catch server-side
          // revocation, email_verified changes, or a 401 forcing logout.
          _user = User.restored;
          _recordAppOpened('resumed');
          unawaited(_refreshMeInBackground());
        } else {
          // Token missing/unparseable/at-or-near expiry — fall back to the
          // original blocking behavior so we find out for sure.
          // A 401 means the token is expired/invalid: clear it and force
          // re-login. Any other error (no network, timeout) keeps the
          // sentinel user so the session remains valid offline.
          try {
            final data = await _service.getMe();
            _user = User.fromMap(data);
            await _unlockEncryption();
            _recordAppOpened('resumed');
          } on ApiException catch (e) {
            if (e.statusCode == 401) {
              await _service.logout();
              _endSession();
              _recordAppOpened('login_required');
            } else {
              _user = User.restored;
              _recordAppOpened('resumed');
            }
          } catch (_) {
            _user = User.restored;
            _recordAppOpened('resumed');
          }
        }
      } else {
        _user = null;
        _recordAppOpened('login_required');
      }
    } catch (_) {
      _user = null;
    } finally {
      _isLoading = false;
      _isRestoring = false;
      notifyListeners();
    }
  }

  /// Fires a one-way "app opened" metrics ping (see [init]). Best-effort and
  /// non-blocking: a failure here must never affect the restore flow, so
  /// errors are swallowed rather than surfaced.
  void _recordAppOpened(String sessionState) {
    unawaited(() async {
      try {
        await _service.appOpened(sessionState);
      } catch (_) {}
    }());
  }

  /// Reconciles an optimistically-restored session (see [init]) with the
  /// server without blocking app start. Mirrors the blocking path's
  /// getMe() handling: a 401 forces logout, any other failure (offline,
  /// timeout) leaves the already-restored sentinel session in place.
  Future<void> _refreshMeInBackground() async {
    try {
      final data = await _service.getMe();
      _user = User.fromMap(data);
      await _unlockEncryption();
      notifyListeners();
    } on ApiException catch (e) {
      if (e.statusCode == 401) {
        await _service.logout();
        _endSession();
        notifyListeners();
      }
    } catch (_) {
      // Offline/timeout — keep the optimistically-restored session.
    }
  }

  /// Ends the session when any request learns the server has ended it
  /// (issue #693) — a password reset or change on another device, say — the
  /// same way a 401 from getMe() does in [_refreshMeInBackground]. Not
  /// [logout]: the on-device caches stay (see [_endSession]).
  ///
  /// `_service.logout()` clears the client's token before its first await,
  /// so later failures of the same token no longer reach here; the flag
  /// covers a service whose logout is still running.
  Future<void> _onSessionEnded() async {
    if (_endingSession) return;
    _endingSession = true;
    try {
      await _service.logout();
    } catch (_) {
      // Signed out in memory whatever the storage does, as in [logout].
    } finally {
      _endSession();
      _endingSession = false;
      notifyListeners();
    }
  }

  /// Reads the `exp` claim (seconds since the Unix epoch) out of a JWT's
  /// payload segment, without verifying its signature — the server remains
  /// the source of truth; this is only used to decide whether [init] can
  /// skip blocking on the network. Returns null if [token] isn't a
  /// well-formed JWT or carries no numeric `exp`.
  static DateTime? _jwtExpiry(String token) {
    final parts = token.split('.');
    if (parts.length != 3) return null;
    try {
      final payload = jsonDecode(
        utf8.decode(base64Url.decode(base64Url.normalize(parts[1]))),
      );
      final exp = payload is Map ? payload['exp'] : null;
      if (exp is! num) return null;
      return DateTime.fromMillisecondsSinceEpoch((exp * 1000).round(), isUtc: true);
    } catch (_) {
      return null;
    }
  }

  Future<void> loginWithPassword(String email, String password) async {
    _setLoading(true);
    try {
      final map = await _service.loginWithPassword(email, password);
      _user = User.fromMap(map);
      _error = null;
      await _unlockEncryption();
    } on Exception catch (e) {
      _error = apiErrorMessage(e);
      _user = null;
    } finally {
      _setLoading(false);
    }
  }

  Future<void> loginWithGoogle(String idToken) async {
    _setLoading(true);
    try {
      final map = await _service.loginWithGoogle(idToken);
      _user = User.fromMap(map);
      _error = null;
      await _unlockEncryption();
    } on Exception catch (e) {
      _error = apiErrorMessage(e);
      _user = null;
    } finally {
      _setLoading(false);
    }
  }

  Future<void> loginWithApple({
    required String idToken,
    required String authorizationCode,
    required String nonce,
    String? givenName,
    String? familyName,
  }) async {
    _setLoading(true);
    try {
      final map = await _service.loginWithApple(
        idToken: idToken,
        authorizationCode: authorizationCode,
        nonce: nonce,
        givenName: givenName,
        familyName: familyName,
      );
      _user = User.fromMap(map);
      _error = null;
      await _unlockEncryption();
    } on Exception catch (e) {
      _error = apiErrorMessage(e);
      _user = null;
    } finally {
      _setLoading(false);
    }
  }

  /// [email] is the login identifier as well as the address the account is
  /// reachable at (issue #110). [firstName] / [lastName] become the display
  /// name server-side.
  Future<void> register(
    String email,
    String password, {
    required String firstName,
    required String lastName,
  }) async {
    _setLoading(true);
    try {
      final map = await _service.register(
        email,
        password,
        firstName: firstName,
        lastName: lastName,
      );
      _user = User.fromMap(map);
      _error = null;
      await _unlockEncryption();
    } on Exception catch (e) {
      _error = apiErrorMessage(e);
      _user = null;
    } finally {
      _setLoading(false);
    }
  }

  Future<void> logout() async {
    try {
      await _service.logout();
    } finally {
      // Signed out whatever fails below or above: the router keeps a user it
      // still sees out of /login, so a failed wipe used to leave a dead
      // session on screen — after an account deletion, for one (issue #429).
      _endSession();
      _error = null;
      notifyListeners();
    }
    // Full wipe, not just a rescope: a signed-out device must not keep
    // another account's cached trip data sitting on disk.
    await projectDataCache.clearAll();
    await photoThumbCache.clearAll();
  }

  /// Ends the session in memory, the same for an explicit logout and for the
  /// 401s that force one (issue #418): the key is locked, fetches started for
  /// this account are forgotten so the next one cannot be handed them, and
  /// the user is nulled — which is what clears `ProjectNotifier`, through its
  /// proxy provider. The on-device caches are [logout]'s alone to wipe: they
  /// are keyed by account, so an expired token does not cost its owner their
  /// offline trips.
  void _endSession() {
    encryption.lock();
    resetInFlightFetches();
    _user = null;
  }

  /// After a successful login/restore, try to unlock encryption on this trusted
  /// device. Harmless no-op when encryption is disabled or this device isn't
  /// approved yet (those fall through to device approval / recovery). Never throws.
  Future<void> _unlockEncryption() async {
    try {
      await encryption.prepareForSession();
    } catch (_) {}
  }

  /// Update the in-memory user from a token-response `user` map.
  void updateUser(Map<String, dynamic> userMap) {
    _user = User.fromMap(userMap);
    notifyListeners();
  }

  /// Re-fetch the profile from the server (e.g. after a forced password change
  /// clears `password_change_required`), so redirects re-evaluate.
  Future<void> refreshProfile() async {
    try {
      _user = User.fromMap(await _service.getMe());
      notifyListeners();
    } catch (_) {}
  }

  /// Consume an emailed verification token (issue #110), then refresh the
  /// profile so the "verify your email" banner clears without a re-login.
  /// Rethrows so the screen can show why a link failed.
  Future<void> verifyEmail(String token) async {
    await _service.verifyEmail(token);
    if (_user != null) await refreshProfile();
  }

  /// Completes a password reset from an emailed link (issue #693): the server
  /// sets the password, ends every other session and signs this device in,
  /// and the service stores that token as a sign-in does. A device already
  /// signed in, perhaps to another account, ends that session first, as a
  /// sign-out would. Rethrows so the screen can show why a link failed; the
  /// current session is untouched then.
  Future<void> resetPassword(String token, String newPassword) async {
    final map = await _service.resetPassword(token, newPassword);
    if (_user != null) _endSession();
    _user = User.fromMap(map);
    _error = null;
    await _unlockEncryption();
    notifyListeners();
  }

  /// Request a fresh verification email. Rethrows [ApiException] so the caller
  /// can distinguish a 429 (too many requests) from a network failure.
  Future<void> resendVerification() => _service.resendVerification();

  void clearError() {
    _error = null;
    notifyListeners();
  }

  // ── helpers ──────────────────────────────────────────────────────────────────

  void _setLoading(bool v) {
    _isLoading = v;
    notifyListeners();
  }
}
