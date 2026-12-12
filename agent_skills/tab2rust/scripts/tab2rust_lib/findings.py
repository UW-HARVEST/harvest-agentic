"""Findings: the arrays of the text scan joined with the records of the debug binary.
detect and translate both use this module, so they give the same class to an array."""
import os
import re

from . import die, keys, lexer, preproc
from .classify import classify, item, text_notes
from .deadcode import DeadCode


def under(path, root):
    return os.path.realpath(path).startswith(os.path.realpath(root) + os.sep)


class Source:
    """All C files under root: initializer candidates with text facts, and the macros."""

    def __init__(self, root):
        self.root = os.path.abspath(root)
        files = lexer.scan_tree(self.root)
        if not files:
            die(f'no C files under {self.root}')
        self.sfs, self.by_real, self.copies = {}, {}, {}
        for p, copies in files.items():
            sf = self.sfs[os.path.relpath(p, self.root)] = lexer.SrcFile(p, os.path.relpath(p, self.root))
            self.copies[sf.rel] = [os.path.realpath(x) for x in [p] + copies]
            for x in self.copies[sf.rel]:
                self.by_real[x] = sf
        self.macros = preproc.Macros(self.sfs.values())
        self.cands = []
        for sf in self.sfs.values():
            for c in lexer.initializers(sf):
                c['facts'] = lexer.extent_facts(sf, c)
                self._bodies(sf, c)
                self.cands.append(c)

    def _bodies(self, sf, c):
        """The files that c includes inside its initializer are its body. Their items count as text items."""
        c['bodies'], c['missing'] = [], []
        for name in c['facts']['includes']:
            rel = os.path.normpath(os.path.join(os.path.dirname(sf.rel), name))
            hits = [rel] if rel in self.sfs else [r for r in self.sfs if r.endswith('/' + name) or r == name]
            if len(hits) == 1:
                c['bodies'].append(hits[0])
                c['items'] += lexer.body_items(self.sfs[hits[0]])
            else:
                c['missing'].append(name)

    def check_paths(self, files, binary):
        """Stop if no file of the debug information is under the source directory."""
        if not any(under(f, self.root) for f in files if f):
            die(f'no source file of {binary} is under {self.root}. The binary was built from other files'
                ' (another copy or another path). Give the source directory of that build, or build again.')

    def attach(self, recs):
        """c['recs']: the records of each candidate. A record matches if it has the file and a line of
        the declaration. With #line, it has the name of the #line file and the presumed line. If no
        record has the name of the candidate there, the other presumed lines are tried (a #line
        directive in an #if branch that the build maybe does not compile: SrcFile.presumed_choices).
        A header table has one record for each unit with other values."""
        by_file, by_line_name = {}, {}
        for r in recs:
            by_file.setdefault(os.path.realpath(r['file']), []).append(r)
        for c in self.cands:
            sf = self.sfs[c['file']]
            span = c['eq_line'] + (1 if c['kind'] == 'concat' else 0) - c['decl_line']
            words = re.findall(r'\w+', c['name'])
            for n, (name, lo) in enumerate(sf.presumed_choices(c['decl_line'])):
                if name is None:
                    pool = [r for x in self.copies[sf.rel] for r in by_file.get(x, [])]
                else:
                    if name not in by_line_name:
                        by_line_name[name] = [r for r in recs if lexer.is_line_file(r['file'], name)]
                    pool = by_line_name[name]
                hits = [r for r in pool if lo <= r['line'] <= lo + span]
                named = [r for r in hits if r['name'] in words]
                if n == 0:
                    c['recs'] = named or hits  # without a name match: a macro renamed the variable
                if named:
                    c['recs'] = named
                    break
        # A file-scope declaration without an initializer before the definition gives the line of the
        # record. Such a record joins the file-scope candidate of the same file and name that has no record.
        joined = {id(r) for c in self.cands for r in c['recs']}
        for c in self.cands:
            if not c['recs'] and c['func'] is None:
                sf = self.sfs[c['file']]
                same = [r for x in self.copies[sf.rel] for r in by_file.get(x, []) if id(r) not in joined
                        and r['name'] == c['name'] and r['func'] is None and r['line'] < c['decl_line']]
                if len(same) == 1:
                    c['recs'] = same
                    joined.add(id(same[0]))

    def not_in_text(self, r):
        """Why the text scan did not find the initializer of record r."""
        if not os.path.exists(r['file']):
            return f'{os.path.basename(r["file"])} does not exist (#line or a generated file)'
        sf = self.by_real.get(os.path.realpath(r['file']))
        if sf is None:
            return f'{r["file"]} is not under the source directory'
        if os.path.realpath(r['file']) != os.path.realpath(sf.path):
            return f'the file is a copy of {sf.rel}'
        m = re.search(r'=\s*([A-Za-z_]\w*)\s*;', sf.lines[r['line'] - 1] if r['line'] <= len(sf.lines) else '')
        if m:
            return f'the initializer is the macro {m.group(1)}'
        return 'the text scan found no initializer'

    def init_text(self, c):
        """The stripped text of the initializer of candidate c (after its '=') and of its body files."""
        text = self.sfs[c['file']].text[c['pos'][0] + 1:c['pos'][1] + 1]
        return text + ''.join('\n' + self.sfs[b].text for b in c['bodies'])

    def literals(self, c):
        """The string literals (bytes) of the initializer of candidate c, of its body files, and of the
        macros that it uses. They are the evidence for the length of its strings."""
        sf = self.sfs[c['file']]
        out = lexer.literal_groups(sf, c['eq_line'], c['l1'])
        for b in c['bodies']:
            out += lexer.literal_groups(self.sfs[b], 1, len(self.sfs[b].lines))
        for name in self.macros.reach(c['facts']['idents']):
            for msf, first, last in self.macros.where[name]:
                out += lexer.literal_groups(msf, first, last)
        return list(dict.fromkeys(out))

    def rel(self, path):
        return os.path.relpath(os.path.realpath(path), os.path.realpath(self.root)) if under(path, self.root) else path


def storage_of(c):
    """Storage from the text, for a candidate without a record."""
    if c['func']:
        return 'function' if re.search(r'\bstatic\b', c['head']) else 'stack'
    return 'file' if re.search(r'\bstatic\b', c['head']) else 'global'


def finding(src, c, rec, named, dead):
    """One report row. named: keys.by_name of all records."""
    f = dict(key=None, name=c['name'] if c else rec['name'], func=rec['func'] if rec else c['func'],
             file=c['file'] if c else src.rel(rec['file']),
             lines=[c['l0'], c['l1']] if c else [rec['line'], rec['line']],
             kind=c['kind'] if c else None, text_items=c['items'] if c else None,
             binary_items=rec['leaves'] if rec else None, ctype=rec['ctype'] if rec else None,
             decl=c['decl'] if c else '', storage=rec['storage'] if rec else storage_of(c),
             units=[src.rel(u) for u in rec['units']] if rec else [], binaries=rec['binaries'] if rec else [])
    if rec is None:
        f.update(cls='DEAD', reasons=[dead.reason(src.sfs[c['file']], c)], notes=text_notes(c))
        return f
    f.update(classify(c, rec, src.macros, None if c else src.not_in_text(rec)))
    f['key'], unique = keys.key_of(rec, named[rec['name']])
    if not unique:
        f['cls'] = 'TAINTED'
        f['reasons'].append(item('key', f'{f["key"]} also selects another array'))
    return f


def collect(src, inv, min_items, exclude=None, only=None):
    """The findings with min_items or more text items, in the files that exclude and only (regular
    expressions of relative paths) select: the file of the variable or a .c file that compiles it.
    A finding is an aggregate: an array, a struct or a union. The text items include the items of
    body files. An aggregate that is not in the text has no text items: its binary values count.
    The PURE findings also get the notes that need the whole report (report_notes)."""
    recs = inv['records']
    src.attach(recs)
    dead, named = DeadCode(inv), keys.by_name(recs)
    out, matched = [], set()  # out: (finding, record or None, candidate or None)
    for c in src.cands:
        matched.update(id(r) for r in c['recs'])
        if c['items'] < min_items:  # an LLM fails on long text, not on a large buffer
            continue
        out += [(finding(src, c, r, named, dead), r, c) for r in c['recs'] if r['aggregate']]
        if not c['recs'] and ('[' in c['head'] or c['kind'] == 'init'):
            out.append((finding(src, c, None, named, dead), None, c))
    for r in recs:
        if id(r) not in matched and r['aggregate'] and r['leaves'] >= min_items and r['addr'] and not r['nobits']:
            out.append((finding(src, None, r, named, dead), r, None))
    out = [x for x in out if lexer.paths_wanted([x[0]['file']] + x[0]['units'], exclude, only)]  # also the compiled files
    report_notes(src, out)
    return [x[0] for x in out]


def report_notes(src, found):
    """Notes of the PURE findings that need the other findings of the report. found: (finding, record,
    candidate) of each finding.
    'targets': the finding has pointers to variables that are not findings of this report, so translate
    needs --with-targets. 'defines': the initializer has #define lines inside. The Rust table does not
    have these macros. The note counts the names that the file uses outside its PURE arrays (a Rust
    table from the tool does not need them, other code does)."""
    shown = {r['id'] for _, r, _ in found if r}
    pure = [x for x in found if x[0]['cls'] == 'PURE']
    spans = {}
    for f, _, c in pure:
        if c:
            spans.setdefault(c['file'], []).append((c['eq_line'], c['l1']))
    for f, r, c in pure:
        hidden = sum(1 for i in r.get('points_to', []) if i not in shown)
        if hidden:
            f['notes'].append(item('targets', f'{hidden} of its {len(r["points_to"])} pointer targets are not in this'
                                              ' report: translate it with --with-targets'))
        names = c['facts']['defines'] if c else []
        if names:
            used = len(lexer.used_outside(src.sfs[c['file']], names, spans[c['file']]))
            how = (': get their values with probe --used-outside and one --span FILE:FIRST-LAST for each PURE array'
                   ' of the file' if used else '')
            f['notes'].append(item('defines', f'{len(names)} #define lines inside, the file uses {used} of the names'
                                              f' outside its PURE arrays{how}'))
