import 'package:material_ui/material_ui.dart';
import 'package:go_router/go_router.dart';
import 'package:provider/provider.dart';

import '../auth/auth_notifier.dart';
import '../auth/verify_email_banner.dart';
import '../billing/trial_notice.dart';
import '../billing/upgrade_sheet.dart';
import '../core/brand.dart';
import '../core/last_opened_project.dart';
import '../core/project_ref.dart';
import '../crypto/encryption.dart';
import '../crypto/recovery_key_banner.dart';
import 'import_conflict_dialog.dart';
import 'pending_invites_card.dart';
import 'project_file.dart';
import 'projects_notifier.dart';

/// Why the trip list was opened instead of a trip (issue #681): the `notice`
/// query param of `/projects`, shown as a snackbar when the list opens.
enum ProjectsNotice {
  /// A trip link from before trips had ids, `?project=<name>` (D5).
  staleLink('stale-link',
      'This link is out of date. Open the trip from your list.'),

  /// A trip whose load answered 404: deleted, or access removed (D11).
  tripUnavailable('trip-unavailable', 'This trip is no longer available.');

  const ProjectsNotice(this.param, this.message);

  final String param;
  final String message;

  /// The `/projects` location that shows this notice.
  String get location => '/projects?notice=$param';

  static ProjectsNotice? parse(String? param) =>
      values.where((n) => n.param == param).firstOrNull;
}

/// Leaves a trip whose load answered 404, own or shared (#681 D11): forgets
/// it as last-opened, so the bare-root redirect cannot loop back into it,
/// and lands on the trip list with [ProjectsNotice.tripUnavailable].
Future<void> leaveUnavailableTrip(BuildContext context) async {
  await clearLastOpenedProject(context.read<AuthNotifier>().user?.id);
  if (!context.mounted) return;
  context.go(ProjectsNotice.tripUnavailable.location);
}

class ProjectsScreen extends StatefulWidget {
  /// Shown once when the list opens: why it opened instead of a trip.
  final ProjectsNotice? notice;

  const ProjectsScreen({super.key, this.notice});

  @override
  State<ProjectsScreen> createState() => _ProjectsScreenState();
}

class _ProjectsScreenState extends State<ProjectsScreen> {
  final _nameCtrl = TextEditingController();

  /// Bumped when something that can change the trial notice's status happened
  /// out of the trip list's sight: a page pushed above this one was closed, or
  /// an import finished. Part of the notice's refresh key (#718).
  int _epoch = 0;

  /// Opens [location] above this screen (which stays mounted) and, on the way
  /// back, tells the notice to read its status again: the plan may have
  /// changed there.
  Future<void> _push(String location) async {
    await context.push(location);
    if (mounted) setState(() => _epoch++);
  }

  @override
  void initState() {
    super.initState();
    _showNotice(widget.notice);
  }

  // A redirect to the list while it is already open reuses this State.
  @override
  void didUpdateWidget(ProjectsScreen oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (widget.notice != oldWidget.notice) _showNotice(widget.notice);
  }

  void _showNotice(ProjectsNotice? notice) {
    if (notice == null) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(notice.message)));
    });
  }

  @override
  void dispose() {
    _nameCtrl.dispose();
    super.dispose();
  }

  Future<String?> _askImportName(
      BuildContext ctx, String defaultName) async {
    final name = await showDialog<String>(
      context: ctx,
      builder: (_) => _ImportNameDialog(defaultName: defaultName),
    );
    return (name == null || name.isEmpty) ? null : name;
  }

  Future<void> _confirmDelete(ProjectRef trip) async {
    final name = trip.name;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Delete project?'),
        content: Text('Delete "$name"? This cannot be undone.'),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(ctx).pop(false),
            child: const Text('Cancel'),
          ),
          TextButton(
            style: TextButton.styleFrom(
                foregroundColor: Theme.of(ctx).colorScheme.error),
            onPressed: () => Navigator.of(ctx).pop(true),
            child: const Text('Delete'),
          ),
        ],
      ),
    );
    if (confirmed == true && mounted) {
      context.read<ProjectsNotifier>().delete(trip);
    }
  }

  Future<void> _logout() async {
    await context.read<AuthNotifier>().logout();
    if (mounted) context.go('/login');
  }

  Future<void> _createProject() async {
    final name = _nameCtrl.text.trim();
    if (name.isEmpty) return;
    final notifier = context.read<ProjectsNotifier>();
    final created = await notifier.create(name);
    if (!mounted) return;
    // By the id the server answered with, never the typed name (#681 D12).
    if (created != null) {
      _nameCtrl.clear();
      context.go(Uri(path: '/view', queryParameters: created.routeParams)
          .toString());
      return;
    }
    await _maybeShowUpgrade(notifier);
  }

  /// A plan limit is not an error the user made — show the upgrade prompt
  /// instead of leaving them with a red message (issue #121).
  Future<void> _maybeShowUpgrade(ProjectsNotifier notifier) async {
    final quota = notifier.quotaError;
    if (quota == null || !mounted) return;
    notifier.clearQuotaError();
    await showUpgradeSheet(context, quota);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final auth = context.watch<AuthNotifier>();

    return Scaffold(
      appBar: AppBar(
        title: Row(
          children: [
            Icon(Icons.map_rounded,
                color: theme.colorScheme.primary, size: 22),
            const SizedBox(width: 8),
            const Text(kAppName),
          ],
        ),
        actions: [
          if (auth.user?.isAdmin ?? false)
            IconButton(
              icon: const Icon(Icons.admin_panel_settings_outlined),
              tooltip: 'Admin dashboard',
              onPressed: () => _push('/admin'),
            ),
          IconButton(
            icon: const Icon(Icons.settings_outlined),
            tooltip: 'Settings',
            onPressed: () => _push('/settings'),
          ),
          // Avatar (Google users)
          if (auth.user?.avatarUrl.isNotEmpty == true)
            Padding(
              padding: const EdgeInsets.only(right: 4),
              child: CircleAvatar(
                radius: 16,
                child: ClipOval(
                  child: Image.network(
                    auth.user!.avatarUrl,
                    width: 32,
                    height: 32,
                    fit: BoxFit.cover,
                    errorBuilder: (_, _, _) =>
                        const Icon(Icons.person, size: 20),
                  ),
                ),
              ),
            ),
          TextButton(
            onPressed: _logout,
            child: const Text('Logout'),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: Stack(
        children: [
          // ── Background: gradient + angular geometry ───────────────────────
          Positioned.fill(
            child: DecoratedBox(
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                  colors: theme.brightness == Brightness.dark
                      ? const [Color(0xFF0D1B2A), Color(0xFF1B2838)]
                      : const [Color(0xFFF1F5F9), Color(0xFFE2E8F0)],
                ),
              ),
            ),
          ),
          Positioned.fill(
            child: CustomPaint(
              painter: _BgPainter(theme.brightness == Brightness.dark),
            ),
          ),
          // ── Content ───────────────────────────────────────────────────────
          SingleChildScrollView(
        padding: const EdgeInsets.all(20),
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 720),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                // ── Unverified-email prompt (issue #110) ──────────────────
                const VerifyEmailBanner(),
                // ── Trial running, or adding paused (#718) ────────────────
                // The notice depends on the trip count: read again when a
                // delete, create or import changes it.
                // The epoch covers what leaves the count unchanged: a replace
                // import, a plan bought on a page pushed above this one.
                Selector<ProjectsNotifier, int?>(
                  selector: (_, n) => n.isLoading ? null : n.projects.length,
                  builder: (_, count, _) => TrialNoticeSlot(
                      refreshKey: count == null ? null : (count, _epoch)),
                ),
                // ── Unconfirmed recovery key (Decision 16) ────────────────
                RecoveryKeyBanner(service: encryption),
                // ── Invites addressed to me (issue #110) ──────────────────
                const PendingInvitesCard(),
                // ── Error banner ──────────────────────────────────────────
                Consumer<ProjectsNotifier>(
                  builder: (_, notifier, _) {
                    if (notifier.error == null) return const SizedBox.shrink();
                    return Container(
                      margin: const EdgeInsets.only(bottom: 16),
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: theme.colorScheme.error.withValues(alpha: 0.12),
                        borderRadius: BorderRadius.circular(8),
                        border:
                            Border.all(color: theme.colorScheme.error),
                      ),
                      child: Text(notifier.error!,
                          style:
                              TextStyle(color: theme.colorScheme.error)),
                    );
                  },
                ),

                // ── New project ───────────────────────────────────────────
                _SectionCard(
                  title: 'New Project',
                  icon: Icons.add_circle_outline,
                  child: Row(
                    children: [
                      Expanded(
                        child: TextField(
                          controller: _nameCtrl,
                          decoration: const InputDecoration(
                              hintText: 'Project name…'),
                          textInputAction: TextInputAction.done,
                          onSubmitted: (_) => _createProject(),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Consumer<ProjectsNotifier>(
                        builder: (_, notifier, _) => ElevatedButton(
                          onPressed:
                              notifier.isLoading ? null : _createProject,
                          style: ElevatedButton.styleFrom(
                              minimumSize: const Size(96, 44)),
                          child: notifier.isLoading
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                      color: Colors.white),
                                )
                              : const Text('Create'),
                        ),
                      ),
                    ],
                  ),
                ),

                const SizedBox(height: 16),

                // ── My trips ─────────────────────────────────────────────
                _SectionCard(
                  title: 'My Trips',
                  icon: Icons.folder_open_outlined,
                  child: Consumer<ProjectsNotifier>(
                    builder: (_, notifier, _) {
                      if (notifier.isLoading && notifier.projects.isEmpty) {
                        return const Padding(
                          padding: EdgeInsets.symmetric(vertical: 24),
                          child:
                              Center(child: CircularProgressIndicator()),
                        );
                      }
                      final mine = notifier.projects
                          .where((p) => !p.isSharedWithMe)
                          .toList();
                      if (mine.isEmpty) {
                        return Padding(
                          padding:
                              const EdgeInsets.symmetric(vertical: 24),
                          child: Center(
                            child: Text('No saved projects yet.',
                                style: theme.textTheme.bodySmall),
                          ),
                        );
                      }
                      return Column(
                        children: [
                          for (int i = 0; i < mine.length; i++) ...[
                            if (i > 0) const Divider(height: 1),
                            _ProjectTile(
                              project: mine[i],
                              onDelete: _confirmDelete,
                            ),
                          ],
                        ],
                      );
                    },
                  ),
                ),

                // ── Shared with me (issue #106) ─────────────────────────────
                Consumer<ProjectsNotifier>(
                  builder: (_, notifier, _) {
                    final shared = notifier.projects
                        .where((p) => p.isSharedWithMe)
                        .toList();
                    if (shared.isEmpty) return const SizedBox.shrink();
                    return Column(
                      children: [
                        const SizedBox(height: 16),
                        _SectionCard(
                          title: 'Shared With Me',
                          icon: Icons.group_outlined,
                          child: Column(
                            children: [
                              for (int i = 0; i < shared.length; i++) ...[
                                if (i > 0) const Divider(height: 1),
                                _ProjectTile(project: shared[i]),
                              ],
                            ],
                          ),
                        ),
                      ],
                    );
                  },
                ),

                const SizedBox(height: 16),

                // ── Import ────────────────────────────────────────────────
                _SectionCard(
                  title: 'Import',
                  icon: Icons.upload_file_outlined,
                  child: Consumer<ProjectsNotifier>(
                    builder: (_, notifier, _) => Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'Import a .$kProjectFileExtension or .$kProjectZipExtension trip file.',
                          style: theme.textTheme.bodySmall,
                        ),
                        const SizedBox(height: 16),
                        OutlinedButton.icon(
                          onPressed: notifier.isLoading
                              ? null
                              : () async {
                                  try {
                                    final picked =
                                        await notifier.pickProjectFile();
                                    if (picked == null || !context.mounted) {
                                      return;
                                    }
                                    final name = await _askImportName(
                                        context, picked.defaultName);
                                    if (name == null || !context.mounted) {
                                      return;
                                    }
                                    // A taken name: keep both, replace, or
                                    // leave it — asked again if a retry
                                    // finds it taken too (issue #452).
                                    final result =
                                        await importResolvingNameConflicts(
                                      upload: (choice) =>
                                          notifier.uploadProjectFile(
                                        file: picked.file,
                                        name: name,
                                        extension: picked.extension,
                                        onConflict: choice,
                                      ),
                                      takeNameConflict: () {
                                        final taken = notifier.nameConflict;
                                        notifier.clearNameConflict();
                                        return context.mounted ? taken : null;
                                      },
                                      ask: (taken) =>
                                          showImportConflictDialog(
                                              context, taken),
                                    );
                                    if (result != null && context.mounted) {
                                      // result is the imported trip's id
                                      // (#681 D12). A replace can change a
                                      // trip's size, not the trip count.
                                      setState(() => _epoch++);
                                      context.go(Uri(
                                              path: '/view',
                                              queryParameters: ProjectRef
                                                      .fromUrl(result)
                                                  .routeParams)
                                          .toString());
                                    } else if (context.mounted) {
                                      await _maybeShowUpgrade(notifier);
                                    }
                                  } on Exception catch (e) {
                                    notifier.setError(e.toString());
                                  }
                                },
                          icon: const Icon(Icons.upload_rounded),
                          label: Text(notifier.isLoading
                              ? 'Importing…'
                              : 'Choose .$kProjectFileExtension or .$kProjectZipExtension file'),
                        ),
                      ],
                    ),
                  ),
                ),

              ],
            ),
          ),
        ),
        ),  // SingleChildScrollView
        ],  // Stack children
      ),   // Stack
    );
  }
}

// ── Background painter ────────────────────────────────────────────────────────

class _BgPainter extends CustomPainter {
  final bool dark;
  const _BgPainter(this.dark);

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width;
    final h = size.height;

    // Diagonal hairline grid (45°)
    final gp = Paint()
      ..color = dark
          ? const Color(0xFFFFFFFF).withValues(alpha: 0.03)
          : const Color(0xFF1D6CF6).withValues(alpha: 0.04)
      ..strokeWidth = 1;
    const step = 48.0;
    for (double t = -h; t < w + h; t += step) {
      canvas.drawLine(Offset(t, 0), Offset(t + h, h), gp);
    }

    // Angular corner wedge (top-right)
    final ap = Paint()
      ..color = const Color(0xFF1D6CF6)
          .withValues(alpha: dark ? 0.05 : 0.04);
    canvas.drawPath(
      Path()
        ..moveTo(w * 0.42, 0)
        ..lineTo(w, 0)
        ..lineTo(w, h * 0.36)
        ..close(),
      ap,
    );
  }

  @override
  bool shouldRepaint(_BgPainter old) => old.dark != dark;
}

// ── Project tile (own or shared — issue #106) ─────────────────────────────────

/// One row in "My Trips" / "Shared With Me": name (+ owner chip when shared),
/// an Open button, and — only for [onDelete] != null, i.e. owned projects —
/// a delete button. Shared tiles have no delete/rename here; leaving a shared
/// trip is member-management UI, out of scope for this unit (see #106 U5).
class _ProjectTile extends StatelessWidget {
  final Map<String, dynamic> project;
  final void Function(ProjectRef trip)? onDelete;

  const _ProjectTile({required this.project, this.onDelete});

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final name = project['name'] as String? ?? 'Untitled';
    final ref = project.ref;
    final ownerName = project.ownerName;
    return ListTile(
      contentPadding: const EdgeInsets.symmetric(horizontal: 0, vertical: 4),
      leading: Icon(Icons.map_outlined, color: theme.colorScheme.primary),
      title: Text(name, style: theme.textTheme.bodyMedium),
      subtitle: ownerName != null && ownerName.isNotEmpty
          ? Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Chip(
                visualDensity: VisualDensity.compact,
                materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                avatar: const Icon(Icons.person_outline, size: 14),
                label: Text('Shared by $ownerName',
                    style: theme.textTheme.bodySmall),
                padding: const EdgeInsets.symmetric(horizontal: 4),
              ),
            )
          : null,
      trailing: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (onDelete != null) ...[
            IconButton(
              icon: const Icon(Icons.delete_outline, size: 20),
              tooltip: 'Delete project',
              color: theme.colorScheme.error,
              onPressed: () => onDelete!(ref),
            ),
            const SizedBox(width: 4),
          ],
          ElevatedButton(
            onPressed: () => context.go(
                Uri(path: '/view', queryParameters: ref.routeParams)
                    .toString()),
            style: ElevatedButton.styleFrom(
              minimumSize: const Size(72, 36),
              padding: const EdgeInsets.symmetric(horizontal: 16),
            ),
            child: const Text('Open'),
          ),
        ],
      ),
    );
  }
}

// ── Reusable section card ─────────────────────────────────────────────────────

class _SectionCard extends StatelessWidget {
  final String title;
  final IconData icon;
  final Widget child;

  const _SectionCard({
    required this.title,
    required this.icon,
    required this.child,
  });

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Icon(icon, color: theme.colorScheme.primary, size: 20),
                const SizedBox(width: 8),
                Text(title, style: theme.textTheme.titleLarge),
              ],
            ),
            const Divider(height: 24),
            child,
          ],
        ),
      ),
    );
  }
}

/// Asks for the name to import a trip under. Owns its text controller, so
/// the controller lives exactly as long as the dialog, closing animation
/// included: disposing it as soon as showDialog returned left the fading
/// dialog using a disposed controller.
class _ImportNameDialog extends StatefulWidget {
  final String defaultName;
  const _ImportNameDialog({required this.defaultName});

  @override
  State<_ImportNameDialog> createState() => _ImportNameDialogState();
}

class _ImportNameDialogState extends State<_ImportNameDialog> {
  late final TextEditingController _ctrl =
      TextEditingController(text: widget.defaultName);

  @override
  void dispose() {
    _ctrl.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: const Text('Project name'),
        content: TextField(
          controller: _ctrl,
          autofocus: true,
          decoration:
              const InputDecoration(hintText: 'Enter a name for this project'),
          textInputAction: TextInputAction.done,
          onSubmitted: (v) => Navigator.of(context).pop(v.trim()),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(null),
            child: const Text('Cancel'),
          ),
          ElevatedButton(
            onPressed: () => Navigator.of(context).pop(_ctrl.text.trim()),
            child: const Text('Import'),
          ),
        ],
      );
}
