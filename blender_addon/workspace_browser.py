"""Folder catalog, selection and layout for the component editor. No Blender IDs."""
from collections import Counter, OrderedDict, defaultdict, deque
from pathlib import PurePosixPath
import re

ALL = ''
UNASSIGNED = '/'


def natural(name):
    return tuple((1, int(word)) if word.isdecimal() else (0, word)
                 for word in re.split(r'(\d+)', name.casefold()))


class PreviewQueue:
    """Coalesce scrolls and searches across browser areas before rendering."""
    def __init__(self):
        self.pages = {}
        self.pending = deque()
        self.ready = OrderedDict()
        self.capacity = 96

    def show(self, owner, keys):
        if self.pages.get(owner, ()) == keys:
            return
        if keys:
            self.pages[owner] = keys
        else:
            self.pages.pop(owner, None)
        self._schedule()

    def retain(self, owners):
        closed = self.pages.keys() - owners.keys()
        if closed:
            for owner in closed:
                del self.pages[owner]
            self._schedule()

    def _schedule(self):
        visible = dict.fromkeys(key for page in self.pages.values() for key in page)
        self.pending.clear()
        for key in visible:
            if key in self.ready:
                self.ready.move_to_end(key)
            else:
                self.pending.append(key)
        # Keep all visible thumbnails resident even with multiple dense grids.
        self.capacity = max(96, len(visible) + 16)
        self._trim()

    def _trim(self):
        while len(self.ready) > self.capacity:
            self.ready.popitem(last=False)

    def store(self, key, pixels):
        self.ready[key] = pixels
        self._trim()


class Index:
    """Build once per scan. Files remain in the workspace and keep their source identity."""
    def __init__(self, items):
        self.folders = []
        self.labels = []
        self.filenames = []
        self.identifiers = []
        self.search = []
        self.flags = []
        self.children = defaultdict(set)
        self.counts = Counter()
        self.counts[ALL] = len(items)
        paths = [PurePosixPath(item.relative) for item in items]
        # Display catalogs relative to the common models/ directory. When
        # browsing several packs keep the pack names to disambiguate assets.
        bases = {p.parts[:p.parts.index('models')+1] if 'models' in p.parts else () for p in paths}
        prefix = len(next(iter(bases))) if len(bases) == 1 else 0
        names = [item.identifier.removeprefix('geometry.') for item in items]
        occurrences = Counter(names)
        for item, path, name in zip(items, paths, names):
            folder = ALL
            for piece in path.parts[prefix:-1]:
                sub = f'{folder}/{piece}' if folder else piece
                self.children[folder].add(sub)
                self.counts[sub] += 1
                folder = sub
            if not folder:
                self.counts[UNASSIGNED] += 1
            self.folders.append(folder or UNASSIGNED)
            stem = path.name.removesuffix('.json').removesuffix('.geo')
            self.labels.append(stem if occurrences[name] > 1 and stem else name)
            self.filenames.append(path.name)
            self.identifiers.append(item.identifier)
            self.search.append(f'{item.identifier} {item.relative}'.casefold())
            self.flags.append((item.has_image, item.has_clip))
        self.children = {key: sorted(values, key=natural) for key, values in self.children.items()}
        suffixes = [name.rsplit('.', 1)[-1] for name in self.labels]
        counts = Counter(suffixes)
        self.short_labels = [suffix if counts[suffix] == 1 else name
                             for suffix, name in zip(suffixes, self.labels)]
        self._filter = self._results = None

    def rows(self, closed):
        """Visible catalog nodes as (path, depth, is_branch)."""
        def visit(path, depth):
            yield path, depth, path == ALL or path in self.children
            if path not in closed:
                for child in self.children.get(path, ()):
                    yield from visit(child, depth+1)
        yield from visit(ALL, 0)
        if ALL not in closed:
            yield UNASSIGNED, 1, False

    def matches(self, catalog=ALL, category='ALL', search='', sort='CATALOG', reverse=False):
        query = (catalog, category, search, sort, reverse)
        if self._filter == query:
            return self._results
        words = search.casefold().split()
        result = []
        for i, (folder, text, (texture, clips)) in enumerate(zip(self.folders, self.search, self.flags)):
            if catalog and folder != catalog and not folder.startswith(catalog+'/'):
                continue
            if ((category == 'IMAGE' and not texture) or (category == 'CLIP' and not clips)
                    or (category == 'NONE' and (texture or clips))):
                continue
            if all(word in text for word in words):
                result.append(i)
        if sort == 'NAME':
            result.sort(key=lambda i: natural(self.labels[i]))
        elif sort == 'FILE':
            result.sort(key=lambda i: natural(self.filenames[i]))
        if reverse:
            result.reverse()
        self._filter, self._results = query, result
        return result


class Layout:
    """One set of coordinates for drawing, pointer hits and keyboard navigation."""
    def __init__(self, size):
        self.size = float(size)
        self.scroll = self.tree_scroll = 0.
        self.closed = set()
        self.indices = []
        self.columns = 1
        self.selected = set()
        self.selection = self.anchor = -1
        self.hover = None
        self.pointer = None
        self.hint = False
        self.previous = None
        self.details = False
        self.catalog = None
        self.box = None
        self._geometry = None
        self.zoom_anchor = None

    def arrange(self, index, indices, selection, width, height, left, compact):
        if self.catalog is not index:
            self.catalog = index
            self.closed = set(index.children.get(ALL, ())) if len(index.children) > 25 else set()
            self.tree_scroll = 0.
        changed = self.indices is not indices
        if changed:
            self.indices = indices
            self.scroll = 0.
            self.hover = None
        self.width, self.height = width, height
        self.left = min(max(132, left), width-135) if left and width >= 280 else 0
        self.compact = compact
        available = max(1, width-self.left-7)
        self.side = min(round(self.size), max(12, available-12))
        self.step = max(24, min(48, round(self.size/4))) if compact else self.side+38
        self.pitch = available if compact else self.side+12
        self.columns = max(1, int(available // self.pitch))
        self.rows = (len(indices)+self.columns-1) // self.columns
        self.limit = max(0., self.rows*self.step-height)
        self.tree = list(index.rows(self.closed))
        self.tree_limit = max(0., 54 + len(self.tree)*20 - height)
        self.tree_scroll = min(self.tree_limit, max(0., self.tree_scroll))
        geometry = (self.columns, self.step, height)
        if changed or self.selection != selection:
            self.select(selection if selection in indices else -1)
        elif self._geometry != geometry:
            if self.zoom_anchor:
                position, fraction, y = self.zoom_anchor
                self.scroll = (position//self.columns + fraction)*self.step - height + y
            elif self._geometry:
                cols, step, old_height = self._geometry
                top = int(self.scroll//step)*cols
                pos = indices.index(self.selection) if self.selection in indices else -1
                if top <= pos < top + (int(old_height//step)+1)*cols:
                    self.reveal()
                else:
                    self.scroll = (top//self.columns)*self.step
        self.zoom_anchor = None
        self._geometry = geometry
        self.scroll = min(self.limit, max(0., self.scroll))

    def zoom_at(self, x, y):
        hit = self.hit(x, y)
        if hit and hit[0] == 'item':
            fraction = ((self.height+self.scroll-y)/self.step) % 1
            self.zoom_anchor = self.indices.index(hit[1]), fraction, y

    def reveal(self):
        if self.selection in self.indices:
            top = self.indices.index(self.selection) // self.columns * self.step
            self.scroll = min(self.limit, max(0, top + self.step - self.height, min(self.scroll, top)))

    def select(self, target, extend=False, toggle=False):
        if extend and self.anchor in self.indices and target in self.indices:
            a, b = sorted((self.indices.index(self.anchor), self.indices.index(target)))
            if not toggle:
                self.selected.clear()
            self.selected.update(self.indices[a:b+1])
        else:
            self.anchor = target
            if toggle and target >= 0:
                self.selected.symmetric_difference_update({target})
            else:
                self.selected = {target} if target >= 0 else set()
        self.selection = target if target in self.selected else next(iter(self.selected), -1)
        self.reveal()
        return self.selection

    def tiles(self):
        first = int(self.scroll // self.step)*self.columns
        count = (int(self.height // self.step) + 2)*self.columns
        for n in range(first, min(len(self.indices), first+count)):
            row, col = divmod(n, self.columns)
            yield self.indices[n], self.left + col*self.pitch, self.height+self.scroll-(row+1)*self.step

    def catalog_rows(self):
        for i, (path, depth, branch) in enumerate(self.tree):
            top = self.height-44+self.tree_scroll-i*20
            if top <= 0:
                break
            if top-20 < self.height-38:
                yield path, depth, branch, top-20

    def bar(self, tree=False):
        h = max(1., self.height - (40 if tree else 0))
        maximum = self.tree_limit if tree else self.limit
        pos = self.tree_scroll if tree else self.scroll
        size = min(h, max(18., h*h/(h+maximum)))
        travel = h-size
        y = travel*(1-pos/maximum) if maximum else 0
        return y, size, maximum/max(1., travel)

    def hit(self, x, y):
        if x < 0 or y < 0 or x >= self.width or y >= self.height:
            return None
        if self.left and abs(x-self.left) <= 3:
            return ('resize', None)
        if x < self.left:
            if self.height-30 <= y <= self.height-8 and 8 <= x < self.left-8:
                return ('refresh' if x >= self.left-28 else 'library', None)
            if self.tree_limit and x > self.left-11 and y < self.height-40:
                return ('tree_scroll', None)
            if y < self.height-38 and 11 <= x < self.left-11:
                for path, depth, branch, bottom in self.catalog_rows():
                    if bottom <= y < bottom+20:
                        if branch and x < 34+14*depth:
                            return ('expand', path)
                        return ('catalog', path)
            return ('side', None)
        if self.limit and x >= self.width-9:
            return ('scroll', None)
        col = int((x-self.left)//self.pitch)
        row = int((self.height+self.scroll-y)//self.step)
        number = self.columns*row+col
        if col < self.columns and 0 <= number < len(self.indices):
            return ('item', self.indices[number])
        return ('blank', None)
