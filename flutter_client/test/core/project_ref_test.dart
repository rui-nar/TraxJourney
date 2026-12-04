// Unit tests for ProjectRef (issue #106 — travel companion; issue #681 — a
// trip is addressed by its permanent id): URL building, route params, JSON
// round-trip, equality by id, the unknown owner/role of a URL-built ref, and
// the ProjectListEntry extension that reads a raw `/api/projects/` entry.

import 'package:flutter_test/flutter_test.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';

void main() {
  group('ProjectRef capability getters', () {
    test('an owner ref is own and may do everything', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip', role: 'owner');
      expect(ref.isOwn, isTrue);
      expect(ref.isOwner, isTrue);
      expect(ref.canManageTrip, isTrue);
      expect(ref.canEditContent, isTrue);
      expect(ref.isViewer, isFalse);
    });

    test('an editor ref is not own', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'editor');
      expect(ref.isOwn, isFalse);
      expect(ref.isOwner, isFalse);
      expect(ref.canEditContent, isTrue);
      expect(ref.canManageTrip, isFalse);
    });

    test('viewer: read-only — no edit or manage capability', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'viewer');
      expect(ref.isViewer, isTrue);
      expect(ref.canEditContent, isFalse);
      expect(ref.canManageTrip, isFalse);
      expect(ref.isOwner, isFalse);
    });

    test('co-owner: can edit content and manage the trip, but is not owner',
        () {
      const ref =
          ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'co-owner');
      expect(ref.isViewer, isFalse);
      expect(ref.canEditContent, isTrue);
      expect(ref.canManageTrip, isTrue);
      expect(ref.isOwner, isFalse);
    });

    test('an unrecognized role string is treated as below every tier', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'bogus');
      expect(ref.canEditContent, isFalse);
      expect(ref.canManageTrip, isFalse);
      expect(ref.isOwner, isFalse);
    });
  });

  // #681 D9b: the URL carries only the id, so a ref built from it knows
  // neither its owner nor the caller's role — and that is not "own".
  group('ProjectRef.fromUrl (owner and role unknown)', () {
    test('is not own and grants no edit or manage permission', () {
      const ref = ProjectRef.fromUrl('abc');
      expect(ref.isRoleKnown, isFalse);
      expect(ref.ownerId, isNull);
      expect(ref.isOwn, isFalse);
      expect(ref.isOwner, isFalse);
      expect(ref.canEditContent, isFalse);
      expect(ref.canManageTrip, isFalse);
    });

    test('a ref built without a role is unknown too, not owner', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip');
      expect(ref.isRoleKnown, isFalse);
      expect(ref.isOwn, isFalse);
      expect(ref.canEditContent, isFalse);
    });

    test('becomes known once the server gives the role', () {
      final ref = const ProjectRef.fromUrl('abc')
          .copyWith(name: 'Trip', ownerId: 7, role: 'editor');
      expect(ref.isRoleKnown, isTrue);
      expect(ref.canEditContent, isTrue);
      expect(ref.canManageTrip, isFalse);
      expect(ref.id, 'abc');
    });

    test('still addresses the trip by its id', () {
      expect(const ProjectRef.fromUrl('abc').path('/meta'),
          '/api/projects/abc/meta');
    });
  });

  group('ProjectRef.path', () {
    test('builds /api/projects/<id>, never the name, and encodes the id', () {
      const ref = ProjectRef(id: 'a b', name: 'Trip A', role: 'owner');
      expect(ref.path(), '/api/projects/a%20b');
      expect(ref.path('/meta'), '/api/projects/a%20b/meta');
    });

    test('a shared trip carries no owner param', () {
      const ref =
          ProjectRef(id: 'abc', name: 'Trip', ownerId: 42, role: 'editor');
      expect(ref.path('/segments'), '/api/projects/abc/segments');
      expect(ref.path('/stats?tags=norway'),
          '/api/projects/abc/stats?tags=norway');
    });
  });

  group('ProjectRef.withOwner (kept for the bodies U4 converts)', () {
    test('owner unknown: URL is returned unchanged', () {
      expect(const ProjectRef.fromUrl('abc').withOwner('/api/memories/'),
          '/api/memories/');
    });

    test('owner known: appends ?owner=<id> or &owner=<id>', () {
      const ref = ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'editor');
      expect(ref.withOwner('/api/memories/'), '/api/memories/?owner=7');
      expect(ref.withOwner('/api/geo/project?x=1'),
          '/api/geo/project?x=1&owner=7');
    });
  });

  group('ProjectRef.routeParams', () {
    test('carries the trip id only, own or shared', () {
      expect(const ProjectRef(id: 'abc', name: 'Trip', role: 'owner')
          .routeParams, {'trip': 'abc'});
      expect(
          const ProjectRef(id: 'abc', name: 'Trip', ownerId: 42, role: 'editor')
              .routeParams,
          {'trip': 'abc'});
    });
  });

  group('ProjectRef JSON', () {
    test('round-trips id, name, owner and role', () {
      const ref =
          ProjectRef(id: 'abc', name: 'Trip', ownerId: 42, role: 'editor');
      final back = ProjectRef.fromJson(ref.toJson());
      expect(back, ref);
      expect(back.name, 'Trip');
      expect(back.ownerId, 42);
      expect(back.role, 'editor');
    });

    test('an unknown role round-trips as unknown', () {
      final back = ProjectRef.fromJson(const ProjectRef.fromUrl('abc').toJson());
      expect(back.isRoleKnown, isFalse);
    });

    // #681 D3: a value a build from before trip ids stored is dropped.
    test('tryFromJson returns null without an id', () {
      expect(ProjectRef.tryFromJson({'name': 'Trip', 'role': 'owner'}), isNull);
      expect(ProjectRef.tryFromJson({'id': '', 'name': 'Trip'}), isNull);
      expect(ProjectRef.tryFromJson({'id': 7, 'name': 'Trip'}), isNull);
    });

    test('fromJson throws FormatException without an id', () {
      expect(() => ProjectRef.fromJson({'name': 'Trip', 'role': 'owner'}),
          throwsFormatException);
    });
  });

  group('ProjectRef equality (#681 D9: by id only)', () {
    test('same id is equal, whatever the name, owner or role', () {
      const a = ProjectRef(id: 'abc', name: 'Old name', role: 'owner');
      const b = ProjectRef(id: 'abc', name: 'New name', ownerId: 1, role: 'editor');
      expect(a, b);
      expect(a.hashCode, b.hashCode);
      expect(const ProjectRef.fromUrl('abc'), a);
    });

    test('a different id is unequal, even with the same name and owner', () {
      expect(const ProjectRef(id: 'abc', name: 'Trip', ownerId: 1),
          isNot(const ProjectRef(id: 'def', name: 'Trip', ownerId: 1)));
    });
  });

  group('ProjectRef.orKnown', () {
    test('takes the known ref for the same trip', () {
      const known = ProjectRef(id: 'abc', name: 'Trip', ownerId: 7, role: 'owner');
      final ref = const ProjectRef.fromUrl('abc').orKnown(known);
      expect(ref.role, 'owner');
      expect(ref.name, 'Trip');
    });

    test('keeps itself for another trip, or none', () {
      const other = ProjectRef(id: 'def', name: 'Other', role: 'owner');
      expect(const ProjectRef.fromUrl('abc').orKnown(other).isRoleKnown, isFalse);
      expect(const ProjectRef.fromUrl('abc').orKnown(null).isRoleKnown, isFalse);
    });
  });

  group('ProjectListEntry (raw /api/projects/ list entry parsing)', () {
    test('parses trip_id/owner_id/owner_name/role from a full entry', () {
      final entry = {
        'trip_id': 'abc',
        'name': 'Trip',
        'filename': 'trip.traxj',
        'owner_id': 7,
        'owner_name': 'Alice',
        'role': 'editor',
      };
      final ref = entry.ref;
      expect(ref, const ProjectRef.fromUrl('abc'));
      expect(ref.name, 'Trip');
      expect(ref.ownerId, 7);
      expect(ref.role, 'editor');
      expect(entry.ownerName, 'Alice');
      expect(entry.isSharedWithMe, isTrue);
    });

    test('an owned entry (role: owner) is own, not "shared with me"', () {
      final entry = {'trip_id': 'abc', 'name': 'Trip', 'owner_id': 1, 'role': 'owner'};
      expect(entry.ref.isOwn, isTrue);
      expect(entry.isSharedWithMe, isFalse);
    });

    // Regression (issue #109): isSharedWithMe used to check `role == 'editor'`,
    // which miscategorized viewer/co-owner entries as "My Trips" instead of
    // "Shared With Me" once those roles existed.
    test('a viewer entry is "shared with me"', () {
      final entry = {'trip_id': 'abc', 'name': 'Trip', 'owner_id': 7, 'role': 'viewer'};
      expect(entry.isSharedWithMe, isTrue);
    });

    test('a co-owner entry is "shared with me"', () {
      final entry = {'trip_id': 'abc', 'name': 'Trip', 'owner_id': 7, 'role': 'co-owner'};
      expect(entry.isSharedWithMe, isTrue);
    });
  });
}
