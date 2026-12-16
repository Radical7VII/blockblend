from types import SimpleNamespace

import pytest

from blender_addon.workspace_browser import ALL, UNASSIGNED, Index, Layout, PreviewQueue


def test_fast_paging_drops_stale_jobs_and_deduplicates_across_areas():
    jobs = PreviewQueue()
    for index in range(0, 10000, 50):
        jobs.show('grid', tuple(range(index, index+50)))
    assert list(jobs.pending) == list(range(9950, 10000))
    jobs.show('list', (0, 9950, 9951))
    assert len(jobs.pending) == 51
    first = jobs.pending.popleft()
    jobs.store(first, None)  # A model without usable geometry must not be retried on every draw.
    jobs.show('grid', ())
    assert list(jobs.pending) == [0, 9951]
    jobs.retain({})
    assert not jobs.pending
    jobs.show('grid', (first, 42))
    assert list(jobs.pending) == [42]


def test_dense_preview_cache_keeps_both_views_resident_and_shrinks():
    jobs = PreviewQueue()
    jobs.show('left', tuple(range(300)))
    jobs.show('right', tuple(range(200, 600)))
    while jobs.pending:
        key = jobs.pending.popleft()
        jobs.store(key, key)
    assert len(jobs.ready) == 600
    jobs.retain({'left': True})
    assert all(jobs.ready[i] == i for i in range(300))
    jobs.show('left', (21, 22, 23))
    assert len(jobs.ready) == 96
    assert all(jobs.ready[i] == i for i in (21, 22, 23))
    assert not jobs.pending


def item(path, name, tex=False, clip=False):
    return SimpleNamespace(relative=path, identifier='geometry.'+name, has_image=tex, has_clip=clip)


def test_tree_filters_and_duplicate_identifiers():
    index = Index([item('models/entity/main/a.geo.json', 'demo.idle', True, True),
                   item('models/entity/b.geo.json', 'demo.idle', False, True),
                   item('models/entity2/c.geo.json', 'demo.box2', True),
                   item('models/root.geo.json', 'demo.box10')])
    assert index.labels == ['a', 'b', 'demo.box2', 'demo.box10']
    assert index.counts[ALL] == 4 and index.counts['entity'] == 2
    assert index.matches('entity') == [0, 1]
    assert index.matches('entity', 'IMAGE') == [0]
    assert index.matches('entity', 'CLIP', 'IDLE b.geo') == [1]
    assert index.matches(category='NONE') == index.matches(UNASSIGNED) == [3]
    assert index.matches(sort='NAME', reverse=True) == [3, 2, 1, 0]
    assert [path for path, _, _ in index.rows({'entity'})] == [ALL, 'entity', 'entity2', UNASSIGNED]
    assert list(index.rows({ALL})) == [(ALL, 0, True)]
    assert index.matches() is index.matches()
    packs = Index([item('rp/models/entity/a.geo.json', 'a'), item('alt/models/entity/b.geo.json', 'b')])
    assert packs.matches('alt') == [1]


@pytest.mark.parametrize('width', [89, 268, 321, 660, 1278])
@pytest.mark.parametrize('size', [32, 72, 96, 180, 256])
@pytest.mark.parametrize('compact', [False, True])
def test_scroll_resize_and_pointer_hits(width, size, compact):
    index = Index([item(f'models/part{i}/body.geo.json', f'part{i}') for i in range(120)])
    state = Layout(size)
    state.arrange(index, index.matches(), 0, width, 410, 240, compact)
    if width < 280:
        assert state.left == 0
    else:
        assert state.hit(state.left, 80)[0] == 'resize'
        assert state.hit(state.left-18, 390) == ('refresh', None)
        assert state.hit(19, 390) == ('library', None)
        assert state.hit(60, 358) == ('catalog', ALL)
        assert state.hit(24, 358) == ('expand', ALL)
    assert state.left + state.pitch*state.columns <= width
    for fraction in (0, .23, .75, 1):
        state.scroll = fraction*state.limit
        for number, x, y in state.tiles():
            if y + state.step < 1 or y >= state.height:
                continue
            cy = (max(y, 0)+min(y+state.step, state.height))/2
            assert state.hit(x+state.pitch/2, cy) == ('item', number)
    state.select(119)
    assert state.scroll == state.limit
    state.select(116, extend=True)
    assert state.selected == {116, 117, 118, 119}
    state.select(117, toggle=True)
    assert state.selected == {116, 118, 119}
    state.arrange(index, index.matches('part1'), 1, width, 410, 240, compact)
    assert state.selected == {1} and state.scroll == 0
