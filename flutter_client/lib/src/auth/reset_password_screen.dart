/// Password-reset landing screen (issue #693).
///
/// Reached from the link in the reset e-mail, signed in or not, so it renders
/// standalone. Setting the password signs this device in: the server returns
/// a session with the new password (the link already proves the inbox), and
/// every other session ends. A dead link shows the server's message and a way
/// to ask for a new one.
library;

import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../api/client.dart' show ApiException, apiErrorMessage;
import 'auth_notifier.dart';
import 'password_rules.dart';

class ResetPasswordScreen extends StatefulWidget {
  final String token;

  const ResetPasswordScreen({super.key, required this.token});

  @override
  State<ResetPasswordScreen> createState() => _ResetPasswordScreenState();
}

class _ResetPasswordScreenState extends State<ResetPasswordScreen> {
  final _next = TextEditingController();
  final _confirm = TextEditingController();
  bool _busy = false;
  String? _error;

  /// The server's message once it has refused the link (404). The form is
  /// useless then: the link is spent or was never valid.
  String? _deadLink;

  @override
  void dispose() {
    _next.dispose();
    _confirm.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    // There is no current password here: the link stands in for it, so the
    // new one fills that slot and only the emptiness and match checks apply.
    final err = changePasswordError(
        current: _next.text, next: _next.text, confirm: _confirm.text);
    if (err != null) {
      setState(() => _error = err);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await context.read<AuthNotifier>().resetPassword(widget.token, _next.text);
      if (mounted) context.go('/projects');
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        if (e.statusCode == 404) {
          _deadLink = apiErrorMessage(e);
        } else {
          _error = apiErrorMessage(e);
        }
      });
    } catch (e) {
      if (mounted) setState(() => _error = apiErrorMessage(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);

    return Scaffold(
      appBar: AppBar(title: const Text('Set a new password')),
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 420),
            child: ListView(
              padding: const EdgeInsets.all(20),
              children: _deadLink != null
                  ? [
                      Icon(Icons.link_off,
                          size: 44, color: theme.colorScheme.error),
                      const SizedBox(height: 16),
                      Text(_deadLink!,
                          textAlign: TextAlign.center,
                          style: theme.textTheme.bodyMedium),
                      const SizedBox(height: 20),
                      FilledButton(
                        onPressed: () => context.go('/forgot-password'),
                        child: const Text('Ask for a new link'),
                      ),
                    ]
                  : [
                      Text(
                        'Choose a new password. Setting it signs you in here '
                        'and signs you out everywhere else.',
                        style: theme.textTheme.bodyMedium,
                      ),
                      const SizedBox(height: 20),
                      TextField(
                        controller: _next,
                        obscureText: true,
                        decoration: const InputDecoration(
                          labelText: 'New password',
                          border: OutlineInputBorder(),
                          isDense: true,
                        ),
                      ),
                      const SizedBox(height: 12),
                      TextField(
                        controller: _confirm,
                        obscureText: true,
                        onSubmitted: (_) => _submit(),
                        decoration: const InputDecoration(
                          labelText: 'Confirm new password',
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
                                child:
                                    CircularProgressIndicator(strokeWidth: 2))
                            : const Text('Set password'),
                      ),
                    ],
            ),
          ),
        ),
      ),
    );
  }
}
