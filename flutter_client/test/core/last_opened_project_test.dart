// Unit tests for the "last opened project" shared_preferences helper
// (issue #93): scoped per-user, write-then-read round trip, and the
// null-userId no-op guard used when auth hasn't resolved yet.
//
// Issue #106 (travel companion) extended this to store a ProjectRef, and
// issue #681 keys it by the trip id: a value stored without one (the pre-#106
// bare name, or a pre-#681 ref) is ignored and deleted.

import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/core/last_opened_project.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';

void main() {
  setUp(() => SharedPreferences.setMockInitialValues({}));

  test('saveLastOpenedProject then readLastOpenedProject round-trips', () async {
    await saveLastOpenedProject('user-1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    expect(await readLastOpenedProject('user-1'), const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
  });

  test('round-trips a shared project ref (owner + role — issue #106)', () async {
    const ref = ProjectRef(id: 'Trip A', name: 'Trip A', ownerId: 42, role: 'editor');
    await saveLastOpenedProject('user-1', ref);
    expect(await readLastOpenedProject('user-1'), ref);
  });

  test('is scoped per-user — user-2 has no value after user-1 writes', () async {
    await saveLastOpenedProject('user-1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    expect(await readLastOpenedProject('user-2'), isNull);
  });

  test('readLastOpenedProject returns null when nothing was ever saved', () async {
    expect(await readLastOpenedProject('user-1'), isNull);
  });

  test('saveLastOpenedProject is a no-op when userId is null', () async {
    await saveLastOpenedProject(null, const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    expect(await readLastOpenedProject('user-1'), isNull);
  });

  test('readLastOpenedProject returns null when userId is null', () async {
    await saveLastOpenedProject('user-1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    expect(await readLastOpenedProject(null), isNull);
  });

  test('a later save overwrites the earlier value for the same user', () async {
    await saveLastOpenedProject('user-1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
    await saveLastOpenedProject('user-1', const ProjectRef(id: 'Trip B', name: 'Trip B', role: 'owner'));
    expect(await readLastOpenedProject('user-1'), const ProjectRef(id: 'Trip B', name: 'Trip B', role: 'owner'));
  });

  // #681 D3: device state stored by name is dropped, not migrated — the user
  // reopens the trip from the list once.
  test('a pre-#106 plain-string value is ignored and deleted', () async {
    SharedPreferences.setMockInitialValues({
      'last_opened_project_user-1': 'Legacy Trip',
    });
    expect(await readLastOpenedProject('user-1'), isNull);
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.containsKey('last_opened_project_user-1'), isFalse);
  });

  test('a pre-#681 ref without an id is ignored and deleted', () async {
    SharedPreferences.setMockInitialValues({
      'last_opened_project_user-1':
          '{"name":"Trip A","ownerId":42,"role":"editor"}',
    });
    expect(await readLastOpenedProject('user-1'), isNull);
    expect(await rootRedirectTarget('user-1'), '/projects');
    final prefs = await SharedPreferences.getInstance();
    expect(prefs.containsKey('last_opened_project_user-1'), isFalse);
  });

  test('a stored ref keeps its name, owner and role', () async {
    await saveLastOpenedProject('user-1',
        const ProjectRef(id: 'abc', name: 'Trip A', ownerId: 42, role: 'editor'));
    final ref = await readLastOpenedProject('user-1');
    expect(ref?.id, 'abc');
    expect(ref?.name, 'Trip A');
    expect(ref?.ownerId, 42);
    expect(ref?.role, 'editor');
  });

  test('rootRedirectTarget opens the trip by its id only, shared or own',
      () async {
    await saveLastOpenedProject('user-1',
        const ProjectRef(id: 'a b', name: 'Trip A', ownerId: 42, role: 'editor'));
    expect(await rootRedirectTarget('user-1'), '/view?trip=a+b');
  });
}
