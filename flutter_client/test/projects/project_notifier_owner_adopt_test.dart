// A ref built from a screen URL carries the trip id only: its owner and role
// are unknown until the server says (issue #681, D9b). The /meta and
// /{trip_id} bodies carry `owner_id` and `caller_role` (D14), and a load or a
// details reload adopts them into the notifier's ref.

import 'package:flutter_test/flutter_test.dart';

import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

import '../helpers/signed_in.dart';

Map<String, dynamic> _emptyGeo() =>
    {'type': 'FeatureCollection', 'features': <dynamic>[]};

class _Service extends ProjectService {
  _Service({this.ownerId, this.callerRole});

  int? ownerId;
  String? callerRole;
  String name = 'Japan';

  Map<String, dynamic> _payload() => {
        'name': name,
        'lock_version': 1,
        'owner_id': ?ownerId,
        'caller_role': ?callerRole,
        'activities': <dynamic>[],
        'items': <dynamic>[],
        'people': <dynamic>[],
        'groups': <dynamic>[],
      };

  @override
  Future<Map<String, dynamic>> getDetailsMeta(ProjectRef ref) async =>
      _payload();

  @override
  Future<Map<String, dynamic>> getDetails(ProjectRef ref,
          {bool bypassCache = false}) async =>
      _payload();

  @override
  Future<Map<String, dynamic>> getLowResGeo(ProjectRef ref) async =>
      _emptyGeo();

  @override
  Future<Map<String, dynamic>> getGeo(ProjectRef ref,
          {bool bypassCache = false}) async =>
      _emptyGeo();
}

Future<ProjectNotifier> _loaded(_Service service, ProjectRef ref) async {
  final notifier = ProjectNotifier(service)
    ..loadRetryBackoff = const [Duration(milliseconds: 1)];
  await notifier.load(ref);
  await pumpEventQueue();
  return notifier;
}

void main() {
  setUp(() {
    signInAs(3);
    projectDataCache.resetForTest();
  });

  test('a load makes a URL-built ref known: name, owner and role', () async {
    final n = await _loaded(_Service(ownerId: 7, callerRole: 'editor'),
        const ProjectRef.fromUrl('j1'));

    expect(n.ref!.id, 'j1');
    expect(n.ref!.name, 'Japan');
    expect(n.ref!.ownerId, 7);
    expect(n.ref!.role, 'editor');
    expect(n.ref!.isRoleKnown, isTrue);
    expect(n.ref!.canEditContent, isTrue);
    expect(n.ref!.isOwn, isFalse);
  });

  test("a load of the caller's own trip says so", () async {
    final n = await _loaded(_Service(ownerId: 3, callerRole: 'owner'),
        const ProjectRef.fromUrl('j1'));

    expect(n.ref!.ownerId, 3);
    expect(n.ref!.isOwn, isTrue);
  });

  test('a body without them leaves the ref as it was', () async {
    final n = await _loaded(_Service(),
        const ProjectRef(id: 'j1', name: 'Japan', ownerId: 7, role: 'viewer'));

    expect(n.ref!.ownerId, 7);
    expect(n.ref!.role, 'viewer');
  });

  test('a details reload adopts them too', () async {
    final service = _Service(ownerId: 7, callerRole: 'editor');
    final n = await _loaded(service, const ProjectRef.fromUrl('j1'));

    // The server now says the caller was promoted, and the trip renamed.
    service
      ..callerRole = 'co-owner'
      ..name = 'Alps';
    await n.reloadDetailsOnly(const ProjectRef.fromUrl('j1'));

    expect(n.ref!.id, 'j1');
    expect(n.ref!.name, 'Alps');
    expect(n.ref!.ownerId, 7);
    expect(n.ref!.role, 'co-owner');
  });
}
