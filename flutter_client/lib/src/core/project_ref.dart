/// Identifies a trip for API addressing (issue #106 — travel companion;
/// roles: issue #109; a permanent id: issue #681).
///
/// The server finds a trip by its `trip_id` alone, for its owner and for
/// every member. The name, owner and role are information: what to show, and
/// what the caller may do.
library;

/// Rank order for the four access tiers — mirrors api/project_access.py's
/// _ROLE_RANK. Higher satisfies a lower minimum.
const Map<String, int> _kRoleRank = {
  'viewer': 0,
  'editor': 1,
  'co-owner': 2,
  'owner': 3,
};

class ProjectRef {
  /// The trip's permanent public id — `trip_id` on the wire (issue #681). The
  /// only thing that identifies the trip: it survives a rename.
  final String id;

  /// The trip's name: display text only, never used to find the trip. Empty
  /// for a ref built from a URL until the server names the trip.
  final String name;

  /// The owning user's id, or null while it is not known: a ref built from a
  /// URL carries only the id (#681 D9b).
  final int? ownerId;

  /// The caller's role on this trip — "viewer", "editor", "co-owner" or
  /// "owner" — or [unknownRole] while the server has not said (D9b). Every
  /// permission getter answers least-privileged while it is unknown.
  final String role;

  /// [role] of a ref whose role the server has not given yet (D9b).
  static const String unknownRole = '';

  const ProjectRef({
    required this.id,
    required this.name,
    this.ownerId,
    this.role = unknownRole,
  });

  /// A ref built from a screen URL, which carries only the trip id (D4). Its
  /// name, owner and role stay unknown until the trip list, an invite or the
  /// trip's own body says (D9b) — not "own", whatever the URL lacks.
  const ProjectRef.fromUrl(this.id)
      : name = '',
        ownerId = null,
        role = unknownRole;

  /// False until the server has given the caller's role (D9b).
  bool get isRoleKnown => role != unknownRole;

  /// True when the caller owns the trip; false while the role is unknown.
  bool get isOwn => role == 'owner';

  /// -1 for an unknown (or unrecognised) role: below every tier.
  int get _rank => _kRoleRank[role] ?? -1;

  /// True when the caller has read-only access — every content-mutation
  /// control should be hidden or disabled.
  bool get isViewer => role == 'viewer';

  /// True when the caller can create/edit/delete trip content (day-meta,
  /// activities, segments, memories, people/groups/encounters, imports) —
  /// editor tier or above.
  bool get canEditContent => _rank >= _kRoleRank['editor']!;

  /// True when the caller can rename the trip, manage share links, and
  /// manage members (invite/remove) — co-owner tier or above.
  bool get canManageTrip => _rank >= _kRoleRank['co-owner']!;

  /// True when the caller is the strict trip owner — the only tier that can
  /// delete the trip, transfer ownership, or grant co-owner access.
  bool get isOwner => role == 'owner';

  /// Appends the `owner` query param to [url] when [ownerId] is known. Kept
  /// only for the request bodies and queries that still name the trip
  /// (memories, journal, people, geo, imports) until they carry `trip_id`
  /// (issue #681, U4). Trip routes go through [path], with no owner.
  String withOwner(String url) {
    final id = ownerId;
    if (id == null) return url;
    return '$url${url.contains('?') ? '&' : '?'}owner=$id';
  }

  /// Builds `/api/projects/{trip_id}` (URL-encoded) with [suffix] appended
  /// (e.g. `/meta`, `/stats?tags=x`). The id names one trip across all
  /// owners, so there is no owner param.
  String path([String suffix = '']) =>
      '/api/projects/${Uri.encodeComponent(id)}$suffix';

  /// [known] when it holds the same trip, else this ref: a ref the app has
  /// already resolved keeps its name, owner and role instead of going back
  /// to unknown — a reload after an import with a URL-built ref, say
  /// (reviews R2-3, R3-3).
  ProjectRef orKnown(ProjectRef? known) =>
      known != null && known == this ? known : this;

  ProjectRef copyWith({String? name, int? ownerId, String? role}) => ProjectRef(
        id: id,
        name: name ?? this.name,
        ownerId: ownerId ?? this.ownerId,
        role: role ?? this.role,
      );

  /// Resolves [role] against the signed-in user's id ([selfId], the string id
  /// exposed by AuthNotifier), as an initial-paint placeholder before the
  /// caller's real role is known. The placeholder guesses "editor" for any
  /// other user's project — the closest thing to a stranger's actual tier
  /// (viewer/editor/co-owner) until ProjectNotifier.load() corrects [role]
  /// from the server's `caller_role` (issue #109). [ownerId] absent — or
  /// equal to [selfId], as own entries in the projects list carry their
  /// owner_id — means the caller owns the project.
  ///
  /// Only the Polarsteps and sync import notifiers still call this. It goes
  /// with them (issue #681 U4), which take ownership from the server instead.
  ProjectRef resolveRoleFor(String? selfId) {
    final id = ownerId;
    final resolved = (id != null && id.toString() != selfId) ? 'editor' : 'owner';
    return resolved == role ? this : copyWith(role: resolved);
  }

  /// Query params for a GoRouter location carrying this ref: the trip id
  /// only (D4) — a name in the URL would go stale on the next rename.
  Map<String, String> get routeParams => {'trip': id};

  Map<String, dynamic> toJson() => {
        'id': id,
        'name': name,
        if (ownerId != null) 'ownerId': ownerId,
        'role': role,
      };

  /// Reads a ref [toJson] wrote. Throws [FormatException] for a value with no
  /// id — one stored by a build from before issue #681, which is dropped, not
  /// migrated (D3). See [tryFromJson].
  factory ProjectRef.fromJson(Map<String, dynamic> json) =>
      tryFromJson(json) ??
      (throw const FormatException('A stored trip without an id'));

  /// [ProjectRef.fromJson], or null for a value with no id (D3).
  static ProjectRef? tryFromJson(Map<String, dynamic> json) {
    final id = json['id'];
    if (id is! String || id.isEmpty) return null;
    return ProjectRef(
      id: id,
      name: json['name'] as String? ?? '',
      ownerId: json['ownerId'] as int?,
      role: json['role'] as String? ?? unknownRole,
    );
  }

  /// Equal when they name the same trip, whatever name, owner or role each
  /// holds (D9). A place that must notice a role change compares [role].
  @override
  bool operator ==(Object other) =>
      identical(this, other) || (other is ProjectRef && other.id == id);

  @override
  int get hashCode => id.hashCode;

  @override
  String toString() => 'ProjectRef($id, "$name"'
      '${ownerId != null ? ', owner=$ownerId' : ''}'
      ', role=${isRoleKnown ? role : '?'})';
}

/// Reads [ProjectRef] and display fields out of a raw `/api/projects/` list
/// entry (`{trip_id, name, filename, owner_id, owner_name, role}` — issues
/// #106, #681).
extension ProjectListEntry on Map<String, dynamic> {
  ProjectRef get ref => ProjectRef(
        id: this['trip_id'] as String,
        name: this['name'] as String? ?? '',
        ownerId: this['owner_id'] as int?,
        role: this['role'] as String? ?? ProjectRef.unknownRole,
      );

  /// The owning user's display name, present only on shared (non-owner)
  /// entries.
  String? get ownerName => this['owner_name'] as String?;

  /// True for any membership role (viewer/editor/co-owner) — not just editor
  /// (issue #109 added the other two; this used to check `== 'editor'`,
  /// which miscategorized viewer/co-owner entries as "My Trips").
  bool get isSharedWithMe => (this['role'] as String? ?? 'owner') != 'owner';
}
