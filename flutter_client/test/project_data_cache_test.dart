// ProjectDataCache — the shared cache underneath ProjectService that (a)
// lets view mode and manage mode reuse each other's already-downloaded geo
// and elevation data instead of re-fetching on every mode toggle, and (b)
// on native platforms, survives an app restart. See project_data_cache.dart
// for the full design rationale.

import 'package:flutter_test/flutter_test.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_data_cache.dart';

void main() {
  setUp(() => projectDataCache.resetForTest());

  const ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

  test('a heavy payload is absent until written', () async {
    expect(await projectDataCache.readLowResGeo(ref), isNull);
    expect(await projectDataCache.readFullGeo(ref), isNull);
    expect(await projectDataCache.readFullDetails(ref), isNull);
  });

  test('onMetaFetched establishes a baseline, then a write is readable', () async {
    projectDataCache.onMetaFetched(ref, {'lock_version': 5, 'name': 'Trip'});
    projectDataCache.writeFullGeo(ref, {'type': 'FeatureCollection'});

    expect(await projectDataCache.readFullGeo(ref),
        {'type': 'FeatureCollection'});
  });

  test('a meta response with an unchanged lock_version does not invalidate '
      'what is already cached', () async {
    projectDataCache.onMetaFetched(ref, {'lock_version': 5});
    projectDataCache.writeFullGeo(ref, {'type': 'FeatureCollection'});

    // Same lock_version arrives again (e.g. a background /meta poll).
    projectDataCache.onMetaFetched(ref, {'lock_version': 5, 'name': 'Trip'});

    expect(await projectDataCache.readFullGeo(ref), isNotNull);
  });

  test('a meta response with a changed lock_version drops every heavy entry',
      () async {
    projectDataCache.onMetaFetched(ref, {'lock_version': 5});
    projectDataCache.writeLowResGeo(ref, {'a': 1});
    projectDataCache.writeFullGeo(ref, {'a': 1});
    projectDataCache.writeFullDetails(ref, {'a': 1});

    projectDataCache.onMetaFetched(ref, {'lock_version': 6}); // project changed elsewhere

    expect(await projectDataCache.readLowResGeo(ref), isNull);
    expect(await projectDataCache.readFullGeo(ref), isNull);
    expect(await projectDataCache.readFullDetails(ref), isNull);
  });

  test('a meta response with no lock_version (older server) is not recorded '
      'as a freshness baseline', () async {
    projectDataCache.onMetaFetched(ref, {'name': 'Trip'}); // no lock_version key

    expect(await projectDataCache.readMetaForOfflineFallback(ref), isNull);
  });

  test('readMetaForOfflineFallback returns the last meta seen', () async {
    projectDataCache.onMetaFetched(ref, {'lock_version': 1, 'name': 'Trip'});
    expect((await projectDataCache.readMetaForOfflineFallback(ref))?['name'],
        'Trip');
  });

  test('two different projects never share an entry', () async {
    const other = ProjectRef(id: 'Other', name: 'Other', role: 'owner');
    projectDataCache.onMetaFetched(ref, {'lock_version': 1});
    projectDataCache.writeFullGeo(ref, {'trip': 'Trip'});
    projectDataCache.onMetaFetched(other, {'lock_version': 1});
    projectDataCache.writeFullGeo(other, {'trip': 'Other'});

    expect(await projectDataCache.readFullGeo(ref), {'trip': 'Trip'});
    expect(await projectDataCache.readFullGeo(other), {'trip': 'Other'});
  });

  test('a same-named trip of another owner is keyed by its own id', () async {
    const mine = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');
    const shared = ProjectRef(id: 'Trip-42', name: 'Trip', ownerId: 42, role: 'owner');
    projectDataCache.onMetaFetched(mine, {'lock_version': 1});
    projectDataCache.writeFullGeo(mine, {'who': 'me'});

    expect(await projectDataCache.readFullGeo(shared), isNull,
        reason: 'a companion trip of the same name must not read the owner\'s cache entry');
  });

  test('entries are keyed by user and trip id, so a rename keeps them '
      '(#681)', () async {
    projectDataCache.setCurrentUser(3);
    projectDataCache.onMetaFetched(
        const ProjectRef(id: 't1', name: 'Japan', ownerId: 7, role: 'editor'),
        {'lock_version': 1});
    projectDataCache.writeFullGeo(
        const ProjectRef(id: 't1', name: 'Japan', ownerId: 7, role: 'editor'),
        {'trip': 't1'});

    expect(projectDataCache.memoryKeys, ['3:t1']);
    expect(
        await projectDataCache
            .readFullGeo(const ProjectRef(id: 't1', name: 'Alps', role: 'editor')),
        {'trip': 't1'},
        reason: 'renamed since');
    expect(await projectDataCache.readFullGeo(const ProjectRef.fromUrl('t1')),
        {'trip': 't1'},
        reason: 'opened from a URL that carries the id only');
  });

  test('setCurrentUser rescopes the cache — switching accounts on one '
      'device must not read the previous account\'s entries', () async {
    projectDataCache.setCurrentUser(1);
    projectDataCache.onMetaFetched(ref, {'lock_version': 1});
    projectDataCache.writeFullGeo(ref, {'who': 'user1'});

    projectDataCache.setCurrentUser(2);
    expect(await projectDataCache.readFullGeo(ref), isNull);
  });

  test('clearAll drops everything', () async {
    projectDataCache.onMetaFetched(ref, {'lock_version': 1});
    projectDataCache.writeFullGeo(ref, {'a': 1});
    await projectDataCache.clearAll();
    expect(await projectDataCache.readFullGeo(ref), isNull);
  });

  group('a geometry write carries the lock_version it was fetched for '
      '(issue #379)', () {
    late List<Map<String, dynamic>> rows;
    setUp(() {
      rows = [];
      projectDataCache.diskWrite = (key, row) async => rows.add(row);
    });

    /// [lockVersionOf] read before a fetch, then an edit's /meta landing
    /// during it.
    int fetchedThenEdited() {
      projectDataCache.onMetaFetched(ref, {'lock_version': 1});
      final before = projectDataCache.lockVersionOf(ref)!;
      projectDataCache.onMetaFetched(ref, {'lock_version': 2});
      rows.clear();
      return before;
    }

    test('lockVersionOf is what the cache holds', () {
      expect(projectDataCache.lockVersionOf(ref), isNull);
      projectDataCache.onMetaFetched(ref, {'lock_version': 7});
      expect(projectDataCache.lockVersionOf(ref), 7);
    });

    test('a seed fetched before an edit writes nothing', () {
      final before = fetchedThenEdited();
      projectDataCache.seedFullGeoToDisk(ref, {'v': 1}, lockVersion: before);
      expect(rows, isEmpty);
    });

    test('a seed with an unchanged version still writes', () {
      projectDataCache.onMetaFetched(ref, {'lock_version': 1});
      final before = projectDataCache.lockVersionOf(ref)!;
      rows.clear();
      projectDataCache.seedFullGeoToDisk(ref, {'v': 1}, lockVersion: before);
      expect(rows.single, containsPair('fullGeo', {'v': 1}));
      expect(rows.single['lockVersion'], 1);
    });

    test('a full or low-res geometry fetched before an edit is not stored',
        () async {
      final before = fetchedThenEdited();
      projectDataCache
        ..writeFullGeo(ref, {'v': 1}, lockVersion: before)
        ..writeLowResGeo(ref, {'v': 1}, lockVersion: before)
        ..promoteFullGeo(ref, {'v': 1}, lockVersion: before);
      expect(rows, isEmpty);
      expect(await projectDataCache.readFullGeo(ref), isNull);
      expect(await projectDataCache.readLowResGeo(ref), isNull);
    });

    test('one fetched at the version on file is stored', () async {
      projectDataCache.onMetaFetched(ref, {'lock_version': 2});
      projectDataCache
        ..writeFullGeo(ref, {'v': 2}, lockVersion: 2)
        ..writeLowResGeo(ref, {'v': 2}, lockVersion: 2);
      expect(await projectDataCache.readFullGeo(ref), {'v': 2});
      expect(await projectDataCache.readLowResGeo(ref), {'v': 2});
    });

    test('one fetched when nothing was on file is stored, as before', () async {
      projectDataCache.writeFullGeo(ref, {'v': 1});
      expect(await projectDataCache.readFullGeo(ref), {'v': 1});
    });

    test('details fetched before an edit are not stored', () async {
      final before = fetchedThenEdited();
      projectDataCache.writeFullDetails(ref, {'v': 1}, lockVersion: before);
      expect(rows, isEmpty);
      expect(await projectDataCache.readFullDetails(ref), isNull);
    });

    test('details fetched at the version on file are stored', () async {
      projectDataCache.onMetaFetched(ref, {'lock_version': 2});
      projectDataCache.writeFullDetails(ref, {'v': 2}, lockVersion: 2);
      expect(await projectDataCache.readFullDetails(ref), {'v': 2});
    });

    test('details fetched when nothing was on file are stored, as before',
        () async {
      projectDataCache.writeFullDetails(ref, {'v': 1});
      expect(await projectDataCache.readFullDetails(ref), {'v': 1});
    });
  });

  group('on-disk schema version (#592)', () {
    Map<String, dynamic> row(int schemaVersion) => {
          'lockVersion': 1,
          'schemaVersion': schemaVersion,
          'meta': {'name': 'Trip'},
        };

    test('a row written before activities carried strava_id is a miss',
        () async {
      projectDataCache.diskRead = (_) async => row(1);
      expect(await projectDataCache.readMetaForOfflineFallback(ref), isNull);
    });

    test('a row at the current version is a hit', () async {
      projectDataCache.diskRead = (_) async => row(2);
      expect(
          (await projectDataCache.readMetaForOfflineFallback(ref))?['name'],
          'Trip');
    });
  });
}
