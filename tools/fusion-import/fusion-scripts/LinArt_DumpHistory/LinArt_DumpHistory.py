# LinArt_DumpHistory - write the timeline of each design in dump_ids.txt to history/<name>.json.
# Rolls the timeline marker to read each feature's inputs, then closes WITHOUT saving.
# All lengths are written in mm, all points in world (root) coordinates unless noted.
import adsk.core, adsk.fusion, traceback, json, os, time, math, re

OUT = os.path.join(os.path.expanduser('~'), 'Documents', 'FusionExport')
HIST = os.path.join(OUT, 'history')
LOG = os.path.join(OUT, 'export_log.txt')
MM = 10.0


def log(msg):
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(time.strftime('%H:%M:%S ') + msg + '\n')


def p3(p):
    return [p.x * MM, p.y * MM, p.z * MM]


def v3(v):
    return [v.x, v.y, v.z]


def occ_transform(comp, design):
    """World transform of a component (identity for root; first occurrence otherwise)."""
    if comp == design.rootComponent:
        return adsk.core.Matrix3D.create(), 1
    occs = design.rootComponent.allOccurrencesByComponent(comp)
    if occs.count == 0:
        return adsk.core.Matrix3D.create(), 0
    return occs.item(0).transform2, occs.count


def to_world(pt, m):
    q = pt.copy()
    q.transformBy(m)
    return q


def expr(param):
    try:
        return {'expr': param.expression, 'value': param.value * MM if param.unit in ('cm', 'mm', 'in', 'm') else param.value,
                'unit': param.unit}
    except Exception:
        return None


def dump_sketch(sk, design):
    m_comp, nocc = occ_transform(sk.parentComponent, design)
    t = sk.transform.copy()
    t.transformBy(m_comp)
    origin, xdir, ydir, zdir = t.getAsCoordinateSystem()
    curves, ids = [], {}

    def sp(pt):  # sketch-space point -> [x, y] mm in the sketch plane
        return [pt.x * MM, pt.y * MM]

    for i, c in enumerate(sk.sketchCurves):
        e = {'i': i, 'construction': c.isConstruction, 'reference': c.isReference}
        ot = c.objectType.split('::')[-1]
        try:
            if ot == 'SketchLine':
                e.update(kind='line', a=sp(c.startSketchPoint.geometry), b=sp(c.endSketchPoint.geometry))
            elif ot == 'SketchCircle':
                e.update(kind='circle', c=sp(c.centerSketchPoint.geometry), r=c.radius * MM)
            elif ot == 'SketchArc':
                g = c.geometry
                ev = g.evaluator
                ok, t0, t1 = ev.getParameterExtents()
                ok, mid = ev.getPointAtParameter((t0 + t1) / 2)
                e.update(kind='arc', a=sp(c.startSketchPoint.geometry), m=sp(mid), b=sp(c.endSketchPoint.geometry))
            else:
                ev = c.geometry.evaluator
                ok, t0, t1 = ev.getParameterExtents()
                pts = []
                for k in range(41):
                    ok, q = ev.getPointAtParameter(t0 + (t1 - t0) * k / 40)
                    pts.append(sp(q))
                e.update(kind='polyline', pts=pts, approx=ot)
        except Exception:
            e.update(kind='error', error=traceback.format_exc().splitlines()[-1], type=ot)
        ids[c.entityToken] = i
        curves.append(e)
    points, point_ids = [], {}
    for p in sk.sketchPoints:
        try:
            if p.connectedEntities is None or p.connectedEntities.count == 0:
                if p != sk.originPoint:
                    point_ids[p.entityToken] = len(points)
                    points.append(sp(p.geometry))
        except Exception:
            pass
    # which curve end or centre each sketch point is, so a dimension can name it in SolidCraft
    roles = {}
    for c in sk.sketchCurves:
        i = ids.get(c.entityToken)
        for role, attr in (('start', 'startSketchPoint'), ('end', 'endSketchPoint'), ('center', 'centerSketchPoint')):
            try:
                pt = getattr(c, attr)
                if pt is not None and pt.entityToken not in roles:
                    roles[pt.entityToken] = {'curve': i, 'role': role}
            except Exception:
                pass

    def ref(ent):
        if ent is None:
            return None
        if ent.objectType.endswith('SketchPoint'):
            if ent == sk.originPoint:
                return {'origin': True}
            if ent.entityToken in roles:
                return roles[ent.entityToken]
            if ent.entityToken in point_ids:
                return {'point': point_ids[ent.entityToken]}
            return None
        if ent.entityToken in ids:
            return {'curve': ids[ent.entityToken]}
        return None

    dims = []
    for d in sk.sketchDimensions:
        ot = d.objectType.split('::')[-1]
        e = {'kind': ot, 'param': expr(d.parameter) if d.parameter else None}
        try:
            if ot in ('SketchDiameterDimension', 'SketchRadialDimension'):
                e['a'] = ref(d.entity)
            elif ot == 'SketchLinearDimension':
                e['a'], e['b'] = ref(d.entityOne), ref(d.entityTwo)
                e['orientation'] = d.orientation
            elif ot == 'SketchOffsetDimension':
                e['a'], e['b'] = ref(d.line), ref(d.entityTwo)
            elif ot == 'SketchAngularDimension':
                e['a'], e['b'] = ref(d.lineOne), ref(d.lineTwo)
        except Exception:
            e['error'] = traceback.format_exc().splitlines()[-1]
        dims.append(e)
    return {'plane': {'origin': p3(origin), 'x_dir': v3(xdir), 'y_dir': v3(ydir), 'normal': v3(zdir)},
            'component': sk.parentComponent.name, 'occurrences': nocc,
            'curves': curves, 'points': points, 'dims': dims}


def loops_of(profile):
    """Profile loops as polylines in the profile's sketch plane (mm)."""
    sk = profile.parentSketch
    out = []
    for lp in profile.profileLoops:
        curves = []  # one point list per profile curve, in the curve's own direction (not chained)
        for pc in lp.profileCurves:
            g = pc.geometry
            ev = g.evaluator
            ok, t0, t1 = ev.getParameterExtents()
            n = 1 if pc.geometryType == adsk.core.Curve3DTypes.Line3DCurveType else 16
            pts = []
            for k in range(n + 1):
                ok, q = ev.getPointAtParameter(t0 + (t1 - t0) * k / n)
                pts.append([q.x * MM, q.y * MM])
            curves.append(pts)
        out.append({'outer': lp.isOuter, 'curves': curves})
    return {'sketch': sk.name, 'loops': out}


def profiles_of(obj):
    items = []
    if obj is None:
        return items
    if hasattr(obj, 'count'):
        for k in range(obj.count):
            items += profiles_of(obj.item(k))
        return items
    ot = obj.objectType.split('::')[-1]
    if ot == 'Profile':
        items.append(loops_of(obj))
    elif ot == 'BRepFace':
        try:
            m, _ = occ_transform(obj.body.parentComponent, obj.body.parentComponent.parentDesign)
            items.append({'face': p3(to_world(obj.pointOnFace, m)), 'face_body': obj.body.name})
        except Exception:
            items.append({'unsupported_profile': ot})
    else:
        items.append({'unsupported_profile': ot})
    return items


def extent(ext):
    ot = ext.objectType.split('::')[-1]
    if ot == 'DistanceExtentDefinition':
        return {'type': 'distance', 'distance': expr(ext.distance)}
    if ot == 'ThroughAllExtentDefinition':
        return {'type': 'through_all', 'positive': ext.isPositiveDirection}
    if ot == 'AngleExtentDefinition':
        return {'type': 'angle', 'angle': ext.angle.value, 'expr': ext.angle.expression}
    if ot == 'FullExtentDefinition':
        return {'type': 'full'}
    return {'type': 'unsupported', 'kind': ot}


OPS = {0: 'join', 1: 'cut', 2: 'intersect', 3: 'new', 4: 'new_component'}


def edge_pts(edges, comp, design):
    """The middle of each edge (pointOnEdge can be a vertex shared by several edges) and its body."""
    m, _ = occ_transform(comp, design)
    out = []
    for e in edges:
        try:
            ev = e.evaluator
            ok, t0, t1 = ev.getParameterExtents()
            ok, q = ev.getPointAtParameter((t0 + t1) / 2)
            if not ok:
                q = e.pointOnEdge
            out.append({'point': p3(to_world(q, m)), 'body': e.body.name})
        except Exception:
            pass
    return out


def names_of(coll):
    out = []
    try:
        for k in range(coll.count):
            x = coll.item(k)
            out.append({'name': getattr(x, 'name', None), 'kind': x.objectType.split('::')[-1]})
    except Exception:
        pass
    return out


def plane_of(tool, m):
    """A planar splitting tool as {origin, normal} in world mm, or a face point for a curved one."""
    to = tool.objectType.split('::')[-1]
    if to == 'ConstructionPlane':
        g = tool.geometry
        n = g.normal.copy()
        n.transformBy(m)
        return {'kind': to, 'origin': p3(to_world(g.origin, m)), 'normal': v3(n)}
    if to == 'BRepFace':
        q = tool.pointOnFace
        ok, n = tool.evaluator.getNormalAtPoint(q)
        n = n.copy()
        n.transformBy(m)
        planar = tool.geometry.objectType.endswith('Plane')
        return {'kind': to, 'planar': planar, 'origin': p3(to_world(q, m)), 'normal': v3(n),
                'body': tool.body.name}
    if to == 'BRepBody':  # split by a whole body
        return {'kind': to, 'body': tool.name}
    return {'kind': to}


def dump_more(ent, ot, comp, design):
    """Inputs of the steps the first version left blank: moves, copies, splits, deleted faces, lofts."""
    m, _ = occ_transform(comp, design)
    out, errs = {}, {}

    def safe(key, fn):
        try:
            out[key] = fn()
        except Exception:
            errs[key] = traceback.format_exc().splitlines()[-1]
    if ot == 'MoveFeature':
        safe('inputs', lambda: names_of(ent.inputEntities))

        def tr():
            t = None
            try:
                t = ent.transform
            except Exception:
                t = ent.definition.transform
            t = t.copy()
            if comp != design.rootComponent:  # local move -> world move: M * T * M^-1
                inv = m.copy()
                inv.invert()
                w = inv
                w.transformBy(t)
                w.transformBy(m)
                t = w
            a = list(t.asArray())
            for k in (3, 7, 11):
                a[k] *= MM
            return a
        safe('matrix', tr)
    elif ot == 'CopyPasteBody':
        safe('sources', lambda: names_of(ent.sourceBody))
        safe('bodies', lambda: [b.name for b in ent.bodies])
    elif ot == 'SplitBodyFeature':
        safe('split_bodies', lambda: [b.name for b in ent.splitBodies])
        safe('tool', lambda: plane_of(ent.splittingTool, m))
        safe('extended', lambda: ent.isSplittingToolExtended)
    elif ot == 'DeleteFaceFeature':
        def faces():
            fl = []
            for attr in ('deletedFaces', 'facesToDelete', 'inputEntities', 'faces', 'deleteFaces', 'faceSet'):
                try:
                    coll = getattr(ent, attr)
                except Exception:
                    continue
                for k in range(coll.count):
                    f = coll.item(k)
                    fl.append({'point': p3(to_world(f.pointOnFace, m)), 'body': f.body.name})
                if fl:
                    return fl
            out['delete_attrs'] = [a for a in dir(ent) if 'face' in a.lower() or 'input' in a.lower()]
            return fl
        safe('faces', faces)
    elif ot == 'LoftFeature':
        def sections():
            s = []
            for k in range(ent.loftSections.count):
                e = ent.loftSections.item(k).entity
                eo = e.objectType.split('::')[-1]
                if eo == 'Profile':
                    s.append({'sketch': e.parentSketch.name, 'profiles': profiles_of(e)})
                elif eo == 'SketchPoint':
                    s.append({'sketch': e.parentSketch.name, 'point': p3(to_world(e.worldGeometry, m))})
                else:
                    s.append(profiles_of(e)[0] if eo == 'BRepFace' else {'unsupported': eo})
            return s
        safe('sections', sections)
        safe('rails', lambda: ent.centerLineOrRails.count)
        safe('op', lambda: OPS.get(ent.operation))
        safe('bodies', lambda: [b.name for b in ent.bodies])
    if errs:
        out['field_errors'] = errs
    return out


def dump_feature(ent, design):
    ot = ent.objectType.split('::')[-1]
    comp = ent.parentComponent if hasattr(ent, 'parentComponent') else design.rootComponent
    base = {'type': ot, 'name': getattr(ent, 'name', ''), 'component': comp.name}
    if ot == 'Sketch':
        base.update(dump_sketch(ent, design))
    elif ot == 'ExtrudeFeature':
        def safe(key, fn):
            try:
                base[key] = fn()
            except Exception:
                base.setdefault('field_errors', {})[key] = traceback.format_exc().splitlines()[-1]
        safe('op', lambda: OPS.get(ent.operation))
        safe('profiles', lambda: profiles_of(ent.profile))
        safe('extent_type', lambda: ent.extentType)
        safe('one', lambda: extent(ent.extentOne))
        safe('two', lambda: extent(ent.extentTwo) if ent.extentType == 2 else None)
        safe('taper', lambda: ent.taperAngleOne.value if ent.taperAngleOne else 0)
        safe('start', lambda: ent.startExtent.objectType.split('::')[-1])
        safe('start_offset', lambda: expr(ent.startExtent.offset)
             if ent.startExtent.objectType.endswith('OffsetStartDefinition') else None)
        safe('bodies', lambda: [b.name for b in ent.bodies])
        safe('participants', lambda: [b.name for b in ent.participantBodies])
        safe('symmetric_full', lambda: ent.extentOne.isFullLength if ent.extentType == 1 else None)
    elif ot == 'HoleFeature':
        def safe(key, fn):
            try:
                base[key] = fn()
            except Exception:
                base.setdefault('field_errors', {})[key] = traceback.format_exc().splitlines()[-1]
        m, _ = occ_transform(comp, design)
        safe('position', lambda: p3(to_world(ent.position, m)))
        safe('direction', lambda: v3(ent.direction))
        safe('diameter', lambda: expr(ent.holeDiameter))
        safe('hole_type', lambda: ent.holeType)
        safe('extent', lambda: extent(ent.extentDefinition))
        safe('cb_diameter', lambda: expr(ent.counterboreDiameter))
        safe('cb_depth', lambda: expr(ent.counterboreDepth))
        safe('cs_diameter', lambda: expr(ent.countersinkDiameter))
        safe('cs_angle', lambda: ent.countersinkAngle.value)
        safe('tip_angle', lambda: ent.tipAngle.value)
        safe('bodies', lambda: [b.name for b in ent.bodies])
    elif ot == 'OffsetFacesFeature':
        m, _ = occ_transform(comp, design)
        faces = list(ent.faces)
        if not faces:
            try:
                faces = list(ent.inputEntities)
            except Exception:
                faces = []
        fl = []
        for f in faces:
            q = f.pointOnFace
            ok, n = f.evaluator.getNormalAtPoint(q)
            nw = n.copy()
            nw.transformBy(m)
            fl.append({'point': p3(to_world(q, m)), 'normal': v3(nw), 'body': f.body.name})
        base.update(faces=fl, distance=expr(ent.distance), bodies=list({f.body.name for f in faces}))
    elif ot == 'RemoveFeature':
        it = ent.itemToRemove
        base.update(remove=getattr(it, 'name', None), remove_type=it.objectType.split('::')[-1])
    elif ot == 'BaseFeature':
        base.update(bodies=[b.name for b in ent.bodies])
        try:  # imported geometry has no history: carry its bodies over as a STEP file
            files = []
            tbm = adsk.fusion.TemporaryBRepManager.get()
            for b in ent.bodies:
                path = os.path.join(HIST, 'base_%s_%s.step' % (re.sub(r'[^A-Za-z0-9_]', '_', ent.name),
                                                                re.sub(r'[^A-Za-z0-9_]', '_', b.name)))
                tbm.exportToFile([tbm.copy(b)], path)
                files.append({'body': b.name, 'step': path})
            base['step_files'] = files
        except Exception:
            base['step_error'] = traceback.format_exc().splitlines()[-1]
    elif ot == 'RevolveFeature':
        ax = ent.axis
        axo = ax.objectType.split('::')[-1]
        axis = None
        m, _ = occ_transform(comp, design)
        if axo == 'SketchLine':
            axis = [p3(to_world(ax.worldGeometry.startPoint, m)), p3(to_world(ax.worldGeometry.endPoint, m))]
        elif axo == 'ConstructionAxis':
            g = ax.geometry
            axis = [p3(to_world(g.origin, m)), p3(to_world(adsk.core.Point3D.create(g.origin.x + g.direction.x, g.origin.y + g.direction.y, g.origin.z + g.direction.z), m))]
        elif axo == 'BRepEdge':
            g = ax.geometry
            axis = [p3(to_world(g.startPoint, m)), p3(to_world(g.endPoint, m))]
        base.update(op=OPS.get(ent.operation), profiles=profiles_of(ent.profile), axis=axis, axis_kind=axo,
                    extent=extent(ent.extentDefinition), bodies=[b.name for b in ent.bodies])
    elif ot == 'FilletFeature':
        sets = []
        for es in ent.edgeSets:
            eo = es.objectType.split('::')[-1]
            if eo == 'ConstantRadiusFilletEdgeSet':
                sets.append({'radius': expr(es.radius), 'edges': edge_pts(es.edges, comp, design)})
            else:
                sets.append({'unsupported': eo})
        base['sets'] = sets
    elif ot == 'ChamferFeature':
        sets = []
        for es in ent.edgeSets:
            eo = es.objectType.split('::')[-1]
            if eo == 'EqualDistanceChamferEdgeSet':
                sets.append({'distance': expr(es.distance), 'edges': edge_pts(es.edges, comp, design)})
            else:
                sets.append({'unsupported': eo})
        base['sets'] = sets
    elif ot == 'ShellFeature':
        m, _ = occ_transform(comp, design)
        faces = []
        for f in ent.inputEntities:
            if f.objectType.endswith('BRepFace'):
                faces.append(p3(to_world(f.pointOnFace, m)))
        base.update(faces=faces, inside=expr(ent.insideThickness) if ent.insideThickness else None,
                    outside=expr(ent.outsideThickness) if ent.outsideThickness else None)
    elif ot in ('MoveFeature', 'CopyPasteBody', 'SplitBodyFeature', 'DeleteFaceFeature', 'LoftFeature'):
        base.update(dump_more(ent, ot, comp, design))
    elif ot == 'CombineFeature':
        base.update(target=ent.targetBody.name, tools=[b.name for b in ent.toolBodies],
                    op=OPS.get(ent.operation), keep=ent.isKeepToolBodies)
    return base


def dump(app, fid):
    doc = app.documents.open(app.data.findFileById(fid), False)
    adsk.doEvents()
    try:
        design = adsk.fusion.Design.cast(doc.products.itemByProductType('DesignProductType'))
        tl = design.timeline
        params = [{'name': p.name, 'expr': p.expression, 'unit': p.unit, 'value': p.value}
                  for p in design.userParameters]
        # A collapsed group hides its steps from the timeline: open every group first (the
        # document is closed without saving, so this changes nothing in the cloud).
        for _ in range(10):
            opened = False
            for i in range(tl.count):
                it = tl.item(i)
                if it.isGroup:
                    g = adsk.fusion.TimelineGroup.cast(it)
                    if g and g.isCollapsed:
                        g.isCollapsed = False
                        opened = True
            if not opened:
                break
        items = []
        prev_after, prev_boxes = {}, {}
        t_start = time.time()
        truncated = False
        for i in range(tl.count):
            it = tl.item(i)
            rec = {'index': i, 'suppressed': it.isSuppressed, 'health': it.healthState}
            if time.time() - t_start > 1200:  # a heavy assembly: keep what was read, go on to the next design
                truncated = True
                break
            if it.isGroup:
                rec['type'] = 'Group'
                items.append(rec)
                continue
            try:
                ent = it.entity
                ot = ent.objectType.split('::')[-1]
                rec['type'] = ot
                rec['name'] = getattr(ent, 'name', '')
                before = ot in ('FilletFeature', 'ChamferFeature', 'ShellFeature', 'CombineFeature',
                                'OffsetFacesFeature', 'RemoveFeature', 'SplitBodyFeature',
                                'DeleteFaceFeature', 'MoveFeature', 'CopyPasteBody')
                try:
                    it.rollTo(before)
                except Exception:
                    try:
                        tl.moveToEnd()
                        it.rollTo(before)
                    except Exception:
                        rec['roll_error'] = traceback.format_exc().splitlines()[-1]
                adsk.doEvents()
                rec.update(dump_feature(ent, design))
                retry = (ot == 'ExtrudeFeature' and 'profiles' in rec.get('field_errors', {})) or \
                        (ot == 'OffsetFacesFeature' and not rec.get('faces')) or \
                        (ot == 'CombineFeature' and 'target' not in rec)
                if retry:  # some inputs can only be read with the timeline on the other side of the step
                    try:
                        it.rollTo(not before)
                        adsk.doEvents()
                        again = dump_feature(ent, design)
                        for k in ('profiles', 'faces', 'target', 'tools', 'op', 'keep'):
                            if again.get(k):
                                rec[k] = again[k]
                        if again.get('profiles'):
                            rec.get('field_errors', {}).pop('profiles', None)
                        rec['read_other_side'] = True
                    except Exception:
                        rec['retry_error'] = traceback.format_exc().splitlines()[-1]
                if ot == 'ExtrudeFeature' and rec.get('op') in ('join', 'cut', 'intersect'):
                    try:  # the bodies a cut/join acts on can only be read with the feature rolled back
                        it.rollTo(True)
                        rec['participants'] = [b.name for b in ent.participantBodies]
                        rec.get('field_errors', {}).pop('participants', None)
                    except Exception:
                        pass
            except Exception:
                rec['error'] = traceback.format_exc().splitlines()[-1]
            if time.time() - t_start > 600:  # past 10 minutes: no more per-step snapshots, only the steps
                items.append(rec)
                continue
            try:  # every body's volume right after this step, to compare the rebuild step by step
                it.rollTo(False)
                after, centers, boxes = {}, {}, {}
                for comp in design.allComponents:
                    m, _ = occ_transform(comp, design)
                    for b in comp.bRepBodies:
                        try:
                            after[b.name] = round(b.volume * 1000.0, 3)
                        except Exception:
                            after[b.name] = None
                        bb = b.boundingBox
                        key = (round(bb.minPoint.x, 6), round(bb.minPoint.y, 6), round(bb.minPoint.z, 6),
                               round(bb.maxPoint.x, 6), round(bb.maxPoint.y, 6), round(bb.maxPoint.z, 6))
                        moved = prev_boxes.get(b.name) != key
                        prev_boxes[b.name] = key
                        if prev_after.get(b.name) != after[b.name] or moved:  # new, changed or moved

                            c = adsk.core.Point3D.create((bb.minPoint.x + bb.maxPoint.x) / 2,
                                                         (bb.minPoint.y + bb.maxPoint.y) / 2,
                                                         (bb.minPoint.z + bb.maxPoint.z) / 2)
                            centers[b.name] = [round(v, 4) for v in p3(to_world(c, m))]
                            lo, hi = p3(to_world(bb.minPoint, m)), p3(to_world(bb.maxPoint, m))
                            boxes[b.name] = [[round(min(lo[k], hi[k]), 4) for k in range(3)],
                                             [round(max(lo[k], hi[k]), 4) for k in range(3)]]
                rec['after'] = after
                rec['after_center'] = centers
                rec['after_bbox'] = boxes
                prev_after = after
            except Exception:
                pass
            items.append(rec)
        tl.moveToEnd()
        bodies = []
        for comp in design.allComponents:
            m, n = occ_transform(comp, design)
            for b in comp.bRepBodies:
                try:
                    vol = b.volume * 1000.0
                except Exception:
                    vol = None
                bb = b.boundingBox
                bodies.append({'name': b.name, 'component': comp.name, 'visible': b.isLightBulbOn,
                               'solid': b.isSolid, 'volume_mm3': vol, 'faces': b.faces.count,
                               'bbox_local': [p3(bb.minPoint), p3(bb.maxPoint)], 'occurrences': n})
        # Imported geometry (base features) has no history: write each of its bodies to STEP through a
        # temporary component. Done last, latest first, so timeline indices above stay valid; the
        # document is closed without saving, so nothing of this reaches the cloud.
        tbm = adsk.fusion.TemporaryBRepManager.get()
        for rec in sorted([r for r in items if r.get('type') == 'BaseFeature'], key=lambda r: -r['index']):
            files = []
            try:
                it = tl.item(rec['index'])
                it.rollTo(False)
                root = design.rootComponent
                for b in list(it.entity.bodies):
                    name, vol = b.name, b.volume * 1000.0
                    bf = root.features.baseFeatures.add()
                    bf.startEdit()
                    copy = root.bRepBodies.add(tbm.copy(b), bf)
                    bf.finishEdit()
                    shown = []
                    for c in design.allComponents:  # STEP leaves hidden bodies out: show only the copy
                        for o in c.bRepBodies:
                            if o.isLightBulbOn:
                                o.isLightBulbOn = False
                                shown.append(o)
                    for o in bf.bodies:
                        o.isLightBulbOn = True
                    path = os.path.join(HIST, 'base_%s_%s.step' % (re.sub(r'[^A-Za-z0-9_]', '_', rec['name']),
                                                                    re.sub(r'[^A-Za-z0-9_]', '_', name)))
                    em = design.exportManager
                    em.execute(em.createSTEPExportOptions(path, root))
                    files.append({'body': name, 'step': path, 'volume_mm3': vol})
                    bf.deleteMe()
                    for o in shown:
                        try:
                            o.isLightBulbOn = True
                        except Exception:
                            pass
                rec['step_files'] = files
                rec.pop('step_error', None)
            except Exception:
                rec['step_error'] = traceback.format_exc().splitlines()[-1]
        return {'name': doc.name, 'id': fid, 'dump_version': 2, 'truncated': truncated, 'params': params, 'timeline': items, 'bodies': bodies,
                'components': [c.name for c in design.allComponents]}
    finally:
        doc.close(False)


def run(context):
    app = adsk.core.Application.get()
    os.makedirs(HIST, exist_ok=True)
    ids = [l.strip() for l in open(os.path.join(OUT, 'dump_ids.txt'), encoding='utf-8') if l.strip()]
    log('=== history dump start: %d designs ===' % len(ids))
    manifest = {}
    try:
        manifest = json.load(open(os.path.join(OUT, 'manifest.json'), encoding='utf-8'))
    except Exception:
        pass
    for fid in ids:
        try:
            short = re.sub(r'[^A-Za-z0-9]', '', fid)[-6:]
            done = [f for f in os.listdir(HIST) if f.endswith('[%s].json' % short)]
            if done and os.environ.get('LINART_REDUMP') is None and len(ids) > 2:
                continue  # resumable for a long batch
            try:  # a design that hung Fusion in an earlier run (started, never finished) is skipped
                prev = open(LOG, encoding='utf-8', errors='replace').read()
            except Exception:
                prev = ''
            if len(ids) > 2 and ('DUMP START %s' % fid) in prev:
                log('DUMP SKIP %s: hung an earlier run' % fid)
                continue
            log('DUMP START %s' % fid)
            data = dump(app, fid)
            data['path'] = manifest.get(fid, {}).get('path')
            name = re.sub(r'[<>:"/\\|?*]', '_', data['name'])
            if len(ids) > 2:
                name = '%s [%s]' % (name, short)
            json.dump(data, open(os.path.join(HIST, name + '.json'), 'w', encoding='utf-8'), indent=1, ensure_ascii=False)
            types = {}
            for it in data['timeline']:
                types[it.get('type', '?')] = types.get(it.get('type', '?'), 0) + 1
            log('DUMP %s: %d items %s' % (data['name'], len(data['timeline']), json.dumps(types)))
        except Exception:
            log('DUMP FAIL %s: %s' % (fid, traceback.format_exc().splitlines()[-1]))
    log('=== history dump done ===')
