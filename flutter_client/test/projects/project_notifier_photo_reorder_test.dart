/// The post-import photo poll shows a pure reorder (#565): a re-sync re-ranks
/// a memory's photos without changing how many there are, and the poll used
/// to swap an item in only when the count changed.
library;

import 'package:flutter_test/flutter_test.dart';
import 'package:traxjourney_client/src/core/project_ref.dart';
import 'package:traxjourney_client/src/projects/project_notifier.dart';
import 'package:traxjourney_client/src/projects/project_service.dart';

const _ref = ProjectRef(id: 'Trip', name: 'Trip', role: 'owner');

class _ReorderedPhotos extends ProjectService {
  _ReorderedPhotos(this.photos);
  final List<String> photos;
  int calls = 0;

  @override
  Future<Map<String, List<String>>> getMemoryPhotos(ProjectRef ref) async {
    calls++;
    return {'mem-1': photos};
  }
}

void main() {
  test('the same photos in a new order replace the shown order', () async {
    final service = _ReorderedPhotos(['c', 'a', 'b']);
    final notifier = ProjectNotifier(service)
      ..ref = _ref
      ..itemsFacetWriter.setItems([
        {
          'item_type': 'memory',
          'memory': {
            'id': 'mem-1',
            'name': 'A day out',
            'photos': ['a', 'b', 'c'],
          },
        },
      ]);
    addTearDown(notifier.dispose);
    final originalItems = notifier.itemsFacet.items;

    notifier.startPhotoPolling(_ref,
        interval: const Duration(milliseconds: 1), maxTicks: 1);
    await Future.delayed(const Duration(milliseconds: 50));

    expect(service.calls, 1);
    final mem = notifier.itemsFacet.items[0]['memory'] as Map;
    expect(mem['photos'], ['c', 'a', 'b']);
    expect(identical(notifier.itemsFacet.items, originalItems), isFalse,
        reason: 'the map\'s marker cache only sees a new list identity');
  });
}
