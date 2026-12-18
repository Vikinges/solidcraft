# LinArt_ExportAll - export every Fusion design in every project to STEP and F3D.
# Opens each design, exports it, closes it WITHOUT saving. Nothing in the cloud changes.
# Resumable: designs already exported (same version) are skipped.
import adsk.core, adsk.fusion, traceback, json, os, re, time

OUT = os.path.join(os.path.expanduser('~'), 'Documents', 'FusionExport')
LOG = os.path.join(OUT, 'export_log.txt')
MANIFEST = os.path.join(OUT, 'manifest.json')


def safe(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip().rstrip('.')
    return name or '_'


def log(msg):
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(time.strftime('%H:%M:%S ') + msg + '\n')


def walk(folder, path):
    for f in folder.dataFiles:
        yield f, path
    for sub in folder.dataFolders:
        yield from walk(sub, path + [safe(sub.name)])


def run(context):
    app = adsk.core.Application.get()
    ui = app.userInterface
    os.makedirs(OUT, exist_ok=True)
    manifest = {}
    if os.path.exists(MANIFEST):
        try:
            manifest = json.load(open(MANIFEST, encoding='utf-8'))
        except Exception:
            manifest = {}
    log('=== start ===')
    try:
        items = []
        for hub in app.data.dataHubs:
            for proj in hub.dataProjects:
                try:
                    for f, path in walk(proj.rootFolder, [safe(hub.name), safe(proj.name)]):
                        items.append((f, path))
                except Exception:
                    log('LIST FAIL project %s: %s' % (proj.name, traceback.format_exc().splitlines()[-1]))
                adsk.doEvents()
        inventory = [{'id': f.id, 'name': f.name, 'ext': f.fileExtension, 'version': f.versionNumber,
                      'path': '/'.join(p)} for f, p in items]
        json.dump(inventory, open(os.path.join(OUT, 'inventory.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
        designs = [(f, p) for f, p in items if f.fileExtension == 'f3d']
        log('found %d files, %d designs' % (len(items), len(designs)))

        # designs that share a name in one folder get a short id so they do not overwrite each other
        counts = {}
        for f, path in designs:
            k = ('/'.join(path), safe(f.name).lower())
            counts[k] = counts.get(k, 0) + 1

        done = failed = skipped = 0
        for i, (f, path) in enumerate(designs, 1):
            key = f.id
            folder = os.path.join(OUT, *path)
            fname = safe(f.name)
            if counts[('/'.join(path), fname.lower())] > 1:
                fname = '%s [%s]' % (fname, re.sub(r'[^A-Za-z0-9]', '', f.id)[-6:])
            base = os.path.join(folder, fname)
            prev = manifest.get(key)
            if (prev and prev.get('status') == 'ok' and prev.get('version') == f.versionNumber
                    and prev.get('f3d') == base + '.f3d'):
                skipped += 1
                continue
            os.makedirs(folder, exist_ok=True)
            entry = {'name': f.name, 'path': '/'.join(path), 'version': f.versionNumber}
            doc = None
            try:
                log('[%d/%d] open %s/%s v%s' % (i, len(designs), '/'.join(path), f.name, f.versionNumber))
                doc = app.documents.open(f, False)
                adsk.doEvents()
                design = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
                em = design.exportManager
                root = design.rootComponent
                bodies = sum(c.bRepBodies.count for c in design.allComponents)
                entry['bodies'] = bodies
                if bodies:
                    em.execute(em.createSTEPExportOptions(base + '.step', root))
                    entry['step'] = base + '.step'
                em.execute(em.createFusionArchiveExportOptions(base + '.f3d', root))
                entry['f3d'] = base + '.f3d'
                entry['status'] = 'ok'
                done += 1
            except Exception:
                entry['status'] = 'fail'
                entry['error'] = traceback.format_exc().splitlines()[-1]
                log('FAIL %s: %s' % (f.name, entry['error']))
                failed += 1
            finally:
                if doc is not None:
                    try:
                        doc.close(False)
                    except Exception:
                        pass
            manifest[key] = entry
            json.dump(manifest, open(MANIFEST, 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
            adsk.doEvents()
        log('=== done: exported %d, failed %d, skipped %d ===' % (done, failed, skipped))
    except Exception:
        log('FATAL ' + traceback.format_exc())
        ui.messageBox('LinArt_ExportAll failed:\n' + traceback.format_exc())
