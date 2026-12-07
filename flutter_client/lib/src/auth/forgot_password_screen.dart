/// "Forgot password?" screen (issue #693): asks the server to e-mail a reset
/// link to an address. The server answers the same 200 whether or not an
/// account uses the address, so the confirmation is the same for every
/// answer; only a failed request shows an error.
library;

import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';

import '../api/client.dart' show apiErrorMessage;
import '../core/design_tokens.dart';
import 'auth_service.dart';

/// Shown after any successful request, whatever the address.
const kForgotPasswordSentMessage =
    "If an account uses this address, we've sent it an e-mail. "
    'The link works for one hour.';

class ForgotPasswordScreen extends StatefulWidget {
  /// The address already typed on the login screen, if any.
  final String? initialEmail;
  final AuthService? service; // injectable for tests

  const ForgotPasswordScreen({super.key, this.initialEmail, this.service});

  @override
  State<ForgotPasswordScreen> createState() => _ForgotPasswordScreenState();
}

class _ForgotPasswordScreenState extends State<ForgotPasswordScreen> {
  late final AuthService _service = widget.service ?? AuthService();
  late final _email = TextEditingController(text: widget.initialEmail ?? '');
  bool _busy = false;
  bool _sent = false;
  String? _error;

  @override
  void dispose() {
    _email.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    final email = _email.text.trim();
    if (email.isEmpty) {
      setState(() => _error = 'Enter your e-mail address.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await _service.forgotPassword(email);
      if (mounted) setState(() => _sent = true);
    } catch (e) {
      if (mounted) setState(() => _error = apiErrorMessage(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final isDark = theme.brightness == Brightness.dark;

    return Scaffold(
      appBar: AppBar(title: const Text('Forgot password')),
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 420),
            child: ListView(
              padding: const EdgeInsets.all(20),
              children: [
                if (_sent) ...[
                  Icon(Icons.mark_email_read_outlined,
                      size: 44, color: isDark ? kSuccessDark : kSuccess),
                  const SizedBox(height: 16),
                  Text(kForgotPasswordSentMessage,
                      textAlign: TextAlign.center,
                      style: theme.textTheme.bodyMedium),
                ] else ...[
                  Text(
                    "Enter the address you sign in with and we'll e-mail you "
                    'a link to set a new password.',
                    style: theme.textTheme.bodyMedium,
                  ),
                  const SizedBox(height: 20),
                  TextField(
                    controller: _email,
                    keyboardType: TextInputType.emailAddress,
                    autocorrect: false,
                    onSubmitted: (_) => _submit(),
                    decoration: const InputDecoration(
                      labelText: 'Email',
                      border: OutlineInputBorder(),
                      isDense: true,
                    ),
                  ),
                  if (_error != null) ...[
                    const SizedBox(height: 12),
                    Text(_error!,
                        style: TextStyle(color: theme.colorScheme.error)),
                  ],
                  const SizedBox(height: 20),
                  FilledButton(
                    onPressed: _busy ? null : _submit,
                    child: _busy
                        ? const SizedBox(
                            height: 18,
                            width: 18,
                            child: CircularProgressIndicator(strokeWidth: 2))
                        : const Text('Send reset link'),
                  ),
                ],
                const SizedBox(height: 12),
                TextButton(
                  onPressed: () => context.go('/login'),
                  child: const Text('Back to sign in'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
