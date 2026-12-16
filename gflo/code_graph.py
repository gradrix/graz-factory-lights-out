"""Static Python navigation for immutable Git snapshots and live scoped worker files."""
import ast
from collections import Counter
import math
import re
import subprocess
from pathlib import Path

from .recipes import repo_map


def words(text):
    return set(re.findall(r'[a-z0-9]{2,}',re.sub(r'([a-z])([A-Z])',r'\1 \2',text).lower()))


def index(files):
    modules = {repo_map.module_name(p):p for p in files if p.endswith('.py')}
    nodes = {}
    for path,text in files.items():
        row = nodes[path] = dict(defs=[], imports=[], users=[], refs=set(), docs=set())
        if not path.endswith('.py'):
            continue
        try:
            tree = ast.parse(text)
        except (ValueError,SyntaxError,RecursionError):
            row['unparsed'] = True
            continue
        row['docs'].update(words(repo_map.summary(tree)))
        for item in tree.body:
            if isinstance(item,repo_map.DEFINITIONS):
                row['defs'].append((item.name,item.lineno))
                row['docs'].update(words(repo_map.summary(item)))
                if isinstance(item,ast.ClassDef):
                    row['defs'].extend((item.name+'.'+c.name,c.lineno) for c in item.body
                                       if isinstance(c,repo_map.DEFINITIONS))
        imports = set()
        for item in ast.walk(tree):
            if isinstance(item,(ast.Import,ast.ImportFrom)):
                imports.update(modules[m] for m in repo_map.imported(path,item) if m in modules)
            elif isinstance(item,ast.Name):
                row['refs'].add(item.id)
            elif isinstance(item,ast.Attribute):
                row['refs'].add(item.attr)
        row['imports'] = sorted(imports-{path})
    for path,row in nodes.items():
        for dep in row['imports']:
            nodes[dep]['users'].append(path)
    return nodes


def rank(nodes, query):
    """Rare matching terms carry more weight. A dependency or caller gets one hop of credit."""
    terms = words(query)
    features = {p:(words(p),words(' '.join(d for d,_ in row['defs'])),row['docs'],
                   words(' '.join(row['refs']))) for p,row in nodes.items()}
    freq = Counter(w for groups in features.values() for w in set.union(*groups)&terms)
    weights = {w:1+math.log((1+len(nodes))/(1+n)) for w,n in freq.items()}
    scores = {}
    looking_for_tests = bool(terms & {'pytest','tests','fixtures'})
    for path, groups in features.items():
        score = sum(k*sum(weights[w] for w in sorted(g&terms)) for k,g in zip((6,5,2,1),groups))
        # Repeated vocabulary in assertions tends to drown out the interface under test.
        if repo_map.is_test(path) and not looking_for_tests:
            score *= .60
        scores[path] = score + (100 if path in query else 0)
    def order(p):
        neighbors = nodes[p]['imports'] + nodes[p]['users']
        bonus = max((scores[n] for n in neighbors),default=0)*.35
        return (-(scores[p]+bonus),p)
    return sorted(nodes,key=order)


def pointers(nodes, paths, query):
    terms = words(query)
    for p in paths:
        row = nodes[p]
        defs = sorted(row['defs'],key=lambda d:-len(words(d[0])&terms))
        yield dict(path=p,definitions=[f'{name[:100]}:{line}' for name,line in defs[:10]],
                   imports=row['imports'][:6],used_by=row['users'][:6],
                   incomplete=bool(row.get('unparsed') or len(defs)>10 or len(row['imports'])>6 or len(row['users'])>6))


def symbols(files, query):
    nodes = index(files)
    order = rank(nodes,query)
    return list(pointers(nodes,order,query))


def snapshot(repo, query, budget=120000, choose=None):
    """Read Git blobs only. No imports, untracked data, symlinks or arbitrary paths."""
    tree = subprocess.check_output(['git','-C',str(repo),'ls-tree','-rlz','HEAD'])
    candidates = {}
    for entry in tree.split(b'\0'):
        if not entry:
            continue
        meta, raw = entry.split(b'\t',1)
        mode,kind,oid,size = meta.split()
        name = raw.decode(errors='replace')
        if (mode not in (b'100644',b'100755') or kind!=b'blob' or
                not (name.endswith('.py') or name in ('README.md','deploy.json','pyproject.toml')) or
                any(part.startswith('.') for part in Path(name).parts)):
            continue
        candidates[name] = (oid,int(size))
    batch = []
    remaining = 8*1024*1024
    terms = words(query)
    for p in sorted(candidates,key=lambda p:(-len(words(p)&terms),p)):
        oid,size = candidates[p]
        if size<=min(remaining,repo_map.MAX_FILE) and len(batch)<2000:
            batch.append(p)
            remaining -= size
    content = {}
    if batch:
        result = subprocess.run(['git','-C',str(repo),'cat-file','--batch'],check=True,capture_output=True,
                                input=b''.join(candidates[p][0]+b'\n' for p in batch)).stdout
        pos = 0
        for p in batch:
            oid,size = candidates[p]
            end = result.index(b'\n',pos)
            if result[pos:end].split()!=[oid,b'blob',str(size).encode()]:
                raise ValueError('Git snapshot changed')
            raw = result[end+1:end+1+size]
            pos = end+size+2
            if not raw.startswith(b'$ANSIBLE_VAULT') and b'\0' not in raw:
                content[p] = raw.decode(errors='replace')
    nodes = scheduled_index(content)
    order = rank(nodes,query)
    # A model can identify concepts that share no words with the implementation.
    # It selects from an allowlist and never supplies a path to the filesystem.
    picks = []
    if choose and (len(order)>80 or sum(len(s.encode()) for s in content.values())>budget):
        catalog = {}
        for path in order:
            names = [name[:80] for name,_ in nodes[path]['defs'] if not name.startswith('_')]
            catalog[path] = names[:6]
        for path in choose(query,catalog):
            if isinstance(path,str) and path in nodes and path not in picks:
                picks.append(path)
        order = picks + [path for path in order if path not in picks]
    selected, omitted = {}, {}
    for p in order:
        size = len(content[p].encode())
        if size<=budget and len(selected)<80:
            selected[p] = content[p]
            budget -= size
        elif len(omitted)<80:
            omitted[p] = size
    graph = dict(selected_by_model=picks,indexed=len(nodes),eligible=len(candidates),
                 files=list(pointers(nodes,order[:12],query)))
    return selected,omitted,graph


def scheduled_index(files):
    from .cpu_pool import dispatch

    def decode(nodes):
        if not isinstance(nodes, dict) or nodes.keys() != files.keys():
            raise ValueError('different snapshot')
        for node in nodes.values():
            if not isinstance(node, dict):
                raise ValueError("invalid module")
            for field in ('docs', 'refs'):
                node[field] = set(node[field])
            node['defs'] = [(name, line) for name, line in node['defs']]
            if any(path not in files for path in node['imports'] + node['users']):
                raise ValueError('unknown dependency')
        return nodes

    return dispatch('index', dict(files=files), lambda: index(files), decode)
