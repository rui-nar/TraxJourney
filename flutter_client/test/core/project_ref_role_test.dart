// Unit tests for clearLastOpenedProject (leave-trip flow). The
// ProjectRef.resolveRoleFor tests (issue #106) were removed with the method:
// ownership now comes from the server (issue #681, D9b).

import 'package:flutter_test/flutter_test.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:traxjourney_client/src/core/last_opened_project.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';

void main() {
  group('clearLastOpenedProject', () {
    setUp(() => SharedPreferences.setMockInitialValues({}));

    test('forgets the recorded project for that user only', () async {
      await saveLastOpenedProject('u1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
      await saveLastOpenedProject('u2', const ProjectRef(id: 'Trip B', name: 'Trip B', role: 'owner'));

      await clearLastOpenedProject('u1');

      expect(await readLastOpenedProject('u1'), isNull);
      expect((await readLastOpenedProject('u2'))?.name, 'Trip B');
    });

    test('no-op for a null user id', () async {
      await saveLastOpenedProject('u1', const ProjectRef(id: 'Trip A', name: 'Trip A', role: 'owner'));
      await clearLastOpenedProject(null);
      expect((await readLastOpenedProject('u1'))?.name, 'Trip A');
    });
  });
}
