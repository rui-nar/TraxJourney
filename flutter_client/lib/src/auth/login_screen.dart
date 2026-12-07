/// Login screen — email/password, Google and Apple Sign-In, link to register.
library;

import 'dart:async' show StreamSubscription;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';
import 'package:google_sign_in/google_sign_in.dart';
import 'package:provider/provider.dart';
import 'package:sign_in_with_apple/sign_in_with_apple.dart'
    show SignInWithAppleButton, SignInWithAppleButtonStyle;

// Web-only import: renderButton() from google_sign_in_web.
// Stubbed on non-web platforms via conditional import.
import 'google_button_stub.dart'
    if (dart.library.js_interop) 'google_button_web.dart';

import '../core/app_version.dart';
import '../core/brand.dart';
import '../core/legal_links.dart';
import '../core/platform.dart';
import '../core/return_to.dart';
import '../core/server_config.dart';
import 'apple_js_loader.dart'
    show
        appleJsLoading,
        appleJsReady,
        appleJsState,
        loadAppleJs,
        preloadAppleJs;
import 'apple_sign_in.dart';
import 'auth_notifier.dart';
import 'google_sign_in_init.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _emailCtrl = TextEditingController();
  final _passwordCtrl = TextEditingController();
  final _formKey = GlobalKey<FormState>();
  bool _obscurePassword = true;
  StreamSubscription<GoogleSignInAuthenticationEvent>? _googleSignInSub;

  /// Counts Apple attempts. On Android a closed Custom Tab never completes
  /// its attempt; the plugin rejects it when the next one starts, and that
  /// stale rejection must not show as an error.
  int _appleAttempt = 0;

  /// Whether a self-hosting override is saved; null until the read returns,
  /// which keeps the Apple button hidden rather than flashing it.
  bool? _customServer;

  @override
  void initState() {
    super.initState();
    readCustomServerUrl().then((url) {
      if (!mounted) return;
      setState(() => _customServer = url != null);
      // Apple's script is fetched only once its button is shown (I1-3).
      if (showAppleSignIn(customServer: url != null)) preloadAppleJs();
    });
    _googleSignInSub = GoogleSignIn.instance.authenticationEvents.listen(
      _handleAuthEvent,
      onError: _handleAuthError,
    );
    // Initialised here, not in main(): on the web this loads Google's script,
    // which only the sign-in page should fetch (#611).
    ensureGoogleSignInInitialized().then((_) {
      if (!mounted) return;
      _attemptLightweightAuthentication();
    }, onError: (_) {
      // A failed initialize() (no platform implementation in a widget test, a
      // misconfigured client ID) leaves the email/password form usable.
    });
  }

  void _attemptLightweightAuthentication() {
    // Best-effort: this can fail either as a synchronous throw or as a
    // rejected Future depending on how the platform call is wrapped — cover
    // both, since the user still has the manual email/password form either
    // way.
    try {
      GoogleSignIn.instance.attemptLightweightAuthentication()?.catchError((_) => null);
    } catch (_) {}
  }

  @override
  void dispose() {
    _emailCtrl.dispose();
    _passwordCtrl.dispose();
    _googleSignInSub?.cancel();
    super.dispose();
  }

  // ── Handlers ──────────────────────────────────────────────────────────────────

  void _handleAuthEvent(GoogleSignInAuthenticationEvent event) {
    if (event is GoogleSignInAuthenticationEventSignIn) {
      _handleGoogleAccount(event.user);
    }
  }

  void _handleAuthError(Object error) {
    if (error is GoogleSignInException &&
        error.code == GoogleSignInExceptionCode.canceled) {
      return;
    }
    _showError('Google sign-in failed: $error');
  }

  String? get _returnTo =>
      GoRouterState.of(context).uri.queryParameters['return_to'];

  void _navigateAfterLogin() {
    // Same relative-path-only guard as the router redirect (issue #111).
    context.go(safeReturnTo(_returnTo) ?? '/projects');
  }

  Future<void> _submit() async {
    if (!(_formKey.currentState?.validate() ?? false)) return;
    final auth = context.read<AuthNotifier>();
    await auth.loginWithPassword(
      _emailCtrl.text.trim(),
      _passwordCtrl.text,
    );
    if (!mounted) return;
    if (auth.user != null) _navigateAfterLogin();
  }

  /// Called when Google Sign-In produces an account — works for both
  /// renderButton (web) and authenticate() (Android/iOS).
  Future<void> _handleGoogleAccount(GoogleSignInAccount account) async {
    try {
      // authentication is a synchronous getter in v7 (no await needed)
      final idToken = account.authentication.idToken;
      if (idToken == null || idToken.isEmpty) {
        _showError('Google sign-in: no ID token received.');
        return;
      }
      if (!mounted) return;
      final auth = context.read<AuthNotifier>();
      await auth.loginWithGoogle(idToken);
      if (!mounted) return;
      if (auth.user != null) _navigateAfterLogin();
    } catch (e) {
      _showError('Google sign-in failed: $e');
    }
  }

  /// Mobile-only: trigger the native Google account picker.
  Future<void> _mobileGoogleSignIn() async {
    if (!GoogleSignIn.instance.supportsAuthenticate()) return;
    try {
      await GoogleSignIn.instance.authenticate(
        scopeHint: ['email', 'profile', 'openid'],
      );
      // Result delivered via authenticationEvents stream → _handleAuthEvent
    } on GoogleSignInException catch (e) {
      if (e.code == GoogleSignInExceptionCode.canceled) return;
      _showError('Google sign-in failed: $e');
    }
  }

  /// Apple's flow, then the server. Cancelling is silent; a failed flow shows
  /// like Google's, and a server refusal lands in the error banner.
  ///
  /// On the web, a tap before Apple's script has loaded (the preload failed)
  /// only retries the load: Apple's popup opened after it would be outside
  /// the click and blocked (I2-1). Once it loads, the user taps again.
  Future<void> _appleSignIn() async {
    if (!appleJsReady) {
      try {
        await loadAppleJs();
      } catch (e) {
        _showError('Apple sign-in failed: $e');
        return;
      }
      _showError('Apple sign-in is ready. Tap Continue with Apple again.');
      return;
    }
    final attempt = ++_appleAttempt;
    final AppleCredential credential;
    try {
      credential = await signInWithApple();
    } on AppleSignInCancelled {
      return;
    } catch (e) {
      if (attempt == _appleAttempt) _showError('Apple sign-in failed: $e');
      return;
    }
    if (!mounted || attempt != _appleAttempt) return;
    final auth = context.read<AuthNotifier>();
    await auth.loginWithApple(
      idToken: credential.idToken,
      authorizationCode: credential.authorizationCode,
      nonce: credential.nonce,
      givenName: credential.givenName,
      familyName: credential.familyName,
    );
    // Before the mounted check: the server has the name even if this screen
    // is gone.
    if (auth.user != null) {
      await forgetPendingAppleName(credential);
    }
    if (!mounted) return;
    if (auth.user != null) _navigateAfterLogin();
  }

  void _showError(String msg) {
    if (!mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(msg)));
  }

  // ── Build ─────────────────────────────────────────────────────────────────────

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final isDark = theme.brightness == Brightness.dark;

    return Scaffold(
      body: Container(
        decoration: BoxDecoration(
          gradient: LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: isDark
                ? const [Color(0xFF0D1B2A), Color(0xFF1B2838)]
                : const [Color(0xFFF1F5F9), Color(0xFFE2E8F0)],
          ),
        ),
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Card(
                child: Padding(
                  padding: const EdgeInsets.all(32),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      // ── Brand header ──────────────────────────────────────
                      Row(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Icon(Icons.map_rounded,
                              color: theme.colorScheme.primary, size: 32),
                          const SizedBox(width: 10),
                          // Scales down rather than overflowing when the
                          // card is narrower than the wordmark.
                          Flexible(
                            child: FittedBox(
                              fit: BoxFit.scaleDown,
                              child: Text(kAppName,
                                  style: theme.textTheme.headlineMedium),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 6),
                      Text('Sign in to continue',
                          style: theme.textTheme.bodySmall),
                      const SizedBox(height: 28),

                      // ── Error banner ──────────────────────────────────────
                      Consumer<AuthNotifier>(
                        builder: (_, auth, _) => auth.error == null
                            ? const SizedBox.shrink()
                            : _ErrorBanner(
                                message: auth.error!,
                                onDismiss: auth.clearError,
                              ),
                      ),

                      // ── Form ──────────────────────────────────────────────
                      Form(
                        key: _formKey,
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            TextFormField(
                              controller: _emailCtrl,
                              decoration: const InputDecoration(
                                labelText: 'Email or username',
                                prefixIcon: Icon(Icons.person_outline),
                              ),
                              autocorrect: false,
                              textInputAction: TextInputAction.next,
                              validator: (v) =>
                                  (v == null || v.trim().isEmpty)
                                      ? 'Required'
                                      : null,
                            ),
                            const SizedBox(height: 16),
                            TextFormField(
                              controller: _passwordCtrl,
                              decoration: InputDecoration(
                                labelText: 'Password',
                                prefixIcon: const Icon(Icons.lock_outline),
                                suffixIcon: IconButton(
                                  icon: Icon(_obscurePassword
                                      ? Icons.visibility_outlined
                                      : Icons.visibility_off_outlined),
                                  onPressed: () => setState(() =>
                                      _obscurePassword = !_obscurePassword),
                                ),
                              ),
                              obscureText: _obscurePassword,
                              textInputAction: TextInputAction.done,
                              onFieldSubmitted: (_) => _submit(),
                              validator: (v) =>
                                  (v == null || v.isEmpty)
                                      ? 'Required'
                                      : null,
                            ),
                            // The address rides as `extra`, not in the URL,
                            // so it stays out of the browser's history.
                            Align(
                              alignment: Alignment.centerRight,
                              child: TextButton(
                                onPressed: () => context.go('/forgot-password',
                                    extra: _emailCtrl.text.trim()),
                                child: const Text('Forgot password?'),
                              ),
                            ),
                            const SizedBox(height: 8),
                            Consumer<AuthNotifier>(
                              builder: (_, auth, _) => auth.isLoading
                                  ? const SizedBox(
                                      height: 44,
                                      child: Center(
                                          child: CircularProgressIndicator()),
                                    )
                                  : ElevatedButton(
                                      onPressed: _submit,
                                      child: const Text('Sign In'),
                                    ),
                            ),
                          ],
                        ),
                      ),

                      const SizedBox(height: 16),
                      Row(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Flexible(
                            child: Text("Don't have an account?",
                                style: theme.textTheme.bodySmall),
                          ),
                          TextButton(
                            onPressed: () {
                              final ret = _returnTo;
                              if (ret != null && ret.isNotEmpty) {
                                context.go('/register?return_to=${Uri.encodeComponent(ret)}');
                              } else {
                                context.go('/register');
                              }
                            },
                            child: const Text('Register'),
                          ),
                        ],
                      ),

                      const Divider(height: 32),

                      // ── Google Sign-In ────────────────────────────────────
                      // Web:    Google's own renderButton() (GIS — correct flow)
                      // Mobile: our OutlinedButton calling signIn()
                      kIsWeb
                          ? buildGoogleSignInButton()
                          : Consumer<AuthNotifier>(
                              builder: (_, auth, _) => OutlinedButton.icon(
                                onPressed: auth.isLoading
                                    ? null
                                    : _mobileGoogleSignIn,
                                icon: Image.network(
                                  'https://www.gstatic.com/firebasejs/ui/2.0.0/images/auth/google.svg',
                                  width: 18,
                                  height: 18,
                                  errorBuilder: (_, _, _) => const Icon(
                                      Icons.account_circle_outlined,
                                      size: 20),
                                ),
                                label:
                                    const Text('Continue with Google'),
                              ),
                            ),

                      // ── Apple Sign-In (issue #580) ────────────────────────
                      if (showAppleSignIn(customServer: _customServer ?? true)) ...[
                        const SizedBox(height: 12),
                        // Disabled while Apple's script loads (web), so a
                        // tap never opens Apple's popup after the click.
                        ValueListenableBuilder(
                          valueListenable: appleJsState,
                          builder: (_, _, _) => Consumer<AuthNotifier>(
                            builder: (_, auth, _) => SignInWithAppleButton(
                              onPressed: auth.isLoading || appleJsLoading
                                  ? null
                                  : _appleSignIn,
                              text: 'Continue with Apple',
                              height: 40,
                              style: isDark
                                  ? SignInWithAppleButtonStyle.white
                                  : SignInWithAppleButtonStyle.black,
                            ),
                          ),
                        ),
                      ],

                      if (isNativeMobile) ...[
                        const SizedBox(height: 8),
                        const SelfHostingLink(),
                      ],
                      const SizedBox(height: 16),
                      // Google sign-in creates the account on first use, so
                      // this screen needs the notice as much as Register.
                      const LegalNotice(action: 'continuing'),
                      const SizedBox(height: 16),
                      VersionText(
                        prefix: '© ${DateTime.now().year} $kAppName · ',
                        style: theme.textTheme.bodySmall?.copyWith(
                          color: theme.colorScheme.onSurfaceVariant,
                        ),
                        textAlign: TextAlign.center,
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

// ── Self-hosting link / current server indicator ─────────────────────────────

/// Shows the currently configured self-hosted server URL, so the user can
/// see which server they're about to sign in to, or — when none is set — a
/// link to configure one. Kept as its own widget (rather than inline in
/// LoginScreen) so it can be pumped in tests without LoginScreen's
/// GoogleSignIn initState wiring (see login_screen_test.dart).
class SelfHostingLink extends StatefulWidget {
  const SelfHostingLink({super.key});

  @override
  State<SelfHostingLink> createState() => SelfHostingLinkState();
}

class SelfHostingLinkState extends State<SelfHostingLink> {
  String? _url;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final url = await readCustomServerUrl();
    if (mounted) setState(() => _url = url);
  }

  Future<void> _openDialog() async {
    final saved = await showDialog<bool>(
      context: context,
      builder: (_) => const ServerConfigDialog(),
    );
    if (saved != true) return;
    await _load();
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(
        content: Text('Server updated — restart the app to apply it.'),
      ));
    }
  }

  @override
  Widget build(BuildContext context) {
    final url = _url;
    if (url == null) {
      return TextButton(
        onPressed: _openDialog,
        child: const Text('Self-hosting? Click here'),
      );
    }
    final theme = Theme.of(context);
    return InkWell(
      onTap: _openDialog,
      borderRadius: BorderRadius.circular(8),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 6),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(Icons.dns_outlined,
                size: 16, color: theme.colorScheme.primary),
            const SizedBox(width: 6),
            Flexible(
              child: Text(
                'Signing in to $url',
                style: theme.textTheme.bodySmall
                    ?.copyWith(color: theme.colorScheme.primary),
                overflow: TextOverflow.ellipsis,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ── Self-hosting server override dialog ──────────────────────────────────────

/// Lets the user point the app at a self-hosted server instead of the
/// built-in default. Pops `true` if a change was saved, so the caller can
/// tell the user a restart is needed.
class ServerConfigDialog extends StatefulWidget {
  const ServerConfigDialog({super.key});

  @override
  State<ServerConfigDialog> createState() => ServerConfigDialogState();
}

class ServerConfigDialogState extends State<ServerConfigDialog> {
  final _urlCtrl = TextEditingController();
  String? _error;
  bool _loaded = false;

  @override
  void initState() {
    super.initState();
    readCustomServerUrl().then((url) {
      if (!mounted) return;
      setState(() {
        _urlCtrl.text = url ?? '';
        _loaded = true;
      });
    });
  }

  @override
  void dispose() {
    _urlCtrl.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final url = _urlCtrl.text.trim();
    if (url.isNotEmpty && !isValidServerUrl(url)) {
      setState(() => _error = 'Enter a full URL, e.g. https://trax.example.com');
      return;
    }
    await writeCustomServerUrl(url);
    if (mounted) Navigator.of(context).pop(true);
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('Self-hosted server'),
      content: !_loaded
          ? const SizedBox(
              height: 48,
              child: Center(child: CircularProgressIndicator()),
            )
          : Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text(
                  'Point this app at your own $kAppName server instead of '
                  'the default one. Leave blank to use the default.',
                ),
                const SizedBox(height: 16),
                TextField(
                  controller: _urlCtrl,
                  decoration: InputDecoration(
                    labelText: 'Server URL',
                    hintText: 'https://trax.example.com',
                    errorText: _error,
                  ),
                  keyboardType: TextInputType.url,
                  autocorrect: false,
                  onChanged: (_) {
                    if (_error != null) setState(() => _error = null);
                  },
                ),
              ],
            ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('Cancel'),
        ),
        ElevatedButton(
          onPressed: _loaded ? _save : null,
          child: const Text('Save'),
        ),
      ],
    );
  }
}

// ── Error banner ───────────────────────────────────────────────────────────────

class _ErrorBanner extends StatelessWidget {
  final String message;
  final VoidCallback onDismiss;
  const _ErrorBanner({required this.message, required this.onDismiss});

  @override
  Widget build(BuildContext context) {
    final color = Theme.of(context).colorScheme.error;
    return Container(
      width: double.infinity,
      margin: const EdgeInsets.only(bottom: 16),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: color.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: color),
      ),
      child: Row(
        children: [
          Icon(Icons.error_outline, color: color, size: 18),
          const SizedBox(width: 8),
          Expanded(
              child:
                  Text(message, style: TextStyle(color: color, fontSize: 13))),
          GestureDetector(
              onTap: onDismiss,
              child: Icon(Icons.close, color: color, size: 16)),
        ],
      ),
    );
  }
}
