import os, re, io, json
from flask import Flask, request, jsonify, send_file, render_template
from pypdf import PdfReader, PdfWriter
import pandas as pd

try:
    import fitz
except ImportError:
    fitz = None

app = Flask(__name__)
STORE_DIR = "Saved_Reports"
os.makedirs(STORE_DIR, exist_ok=True)
CACHE = {"tr": [], "gs": [], "disc": [], "tr_years": {}, "tr_flow_disc": [], "gs_years": {}, "gs_flow_disc": []}

def _pdf_pages_text(pdf_bytes):
    if fitz:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        return [p.get_text("text") or "" for p in doc]
    return [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages]

def _norm_n(x):
    return re.sub(r'\s+', ' ', re.sub(r'\(.*?\)', '', str(x or ''))).strip().upper()

def clean(s):
    if not s: return "-"
    s = re.sub(r'\(.*?\)', ' ', s)
    s = re.split(r'\b(?:Sl\.?\s*No\.?|Roll\s*No\.?|Session|Mother|Father|Enrollment)\b', s, flags=re.I)[0]
    s = re.sub(r'\b(?:REGULAR|EX|BACK|COP|PASS|FAIL|PCP|PWG|DROP\s*OUT|DROPOUT|[A-F][+]?)\b', ' ', s, flags=re.I)
    return re.sub(r'\s+', ' ', re.sub(r'[\d\-_.]+', ' ', s)).strip() or "-"

def _align_tr_names(rec, ref):
    rl1 = [clean(x) for x in rec.get("rl", []) if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3]
    rl2 = [clean(x) for x in ref.get("rl", []) if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3]
    w1 = _norm_n(" ".join(rl1)) if rl1 else _norm_n(f"{rec.get('name','')} {rec.get('father','')} {rec.get('mother','')}")
    w2 = _norm_n(" ".join(rl2)) if rl2 else _norm_n(f"{ref.get('name','')} {ref.get('father','')} {ref.get('mother','')}")
    c1, c2 = re.sub(r'[^A-Z]', '', w1), re.sub(r'[^A-Z]', '', w2)
    if c1 and c2 and (c1 == c2 or c1 in c2 or c2 in c1):
        rec["name"], rec["father"], rec["mother"] = ref["name"], ref["father"], ref["mother"]
        return
    if len(rl1) == 4:
        rn, rf, rm = _norm_n(ref.get("name")), _norm_n(ref.get("father")), _norm_n(ref.get("mother"))
        if _norm_n(f"{rl1[0]} {rl1[1]}") == rn: rec["name"], rec["father"], rec["mother"] = f"{rl1[0]} {rl1[1]}", rl1[2], rl1[3]
        elif _norm_n(f"{rl1[1]} {rl1[2]}") == rf: rec["name"], rec["father"], rec["mother"] = rl1[0], f"{rl1[1]} {rl1[2]}", rl1[3]
        elif _norm_n(f"{rl1[2]} {rl1[3]}") == rm: rec["name"], rec["father"], rec["mother"] = rl1[0], rl1[1], f"{rl1[2]} {rl1[3]}"

def _auto_fix_all_years(yr_data, sorted_yrs):
    ref_map = {}
    for y in sorted_yrs:
        for r in yr_data.get(y, yr_data.get(str(y), [])):
            rl = [clean(x) for x in r.get("rl", []) if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3]
            if len(rl) == 3 and r["roll"] not in ref_map:
                ref_map[r["roll"]] = {"name": rl[0], "father": rl[1], "mother": rl[2], "rl": rl}
    for y in sorted_yrs:
        for r in yr_data.get(y, yr_data.get(str(y), [])):
            ref = ref_map.get(r["roll"])
            if ref: _align_tr_names(r, ref)

def parse_tr_bytes(pdf_bytes):
    out = []
    for t in _pdf_pages_text(pdf_bytes):
        for r in list(dict.fromkeys(re.findall(r'\b(\d{12,13})\b', t))):
            b = t[t.find(r):t.find(r)+1600]
            em = re.search(r'\b(\d{15})\b', b); en = em.group(1) if em else "-"
            rl = [clean(x) for x in (b[:em.start()] if em else b).split('\n')[1:] if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3]
            sg = {f"s{s}": (f"{float(m.group(1)):.2f}" if (m:=re.search(rf'SGPA{s}\s*[-:]?\s*(\d+\.\d+)',b,re.I)) else "-") for s in range(1,11)}
            tot = tm.group(1) if (tm:=re.search(r'\b(\d{3,4}/\d{3,4})\b',b)) else "-"
            cg = cm.group(1) if (tm and (cm:=re.search(r'\b(\d+\.\d{2})\b',b[b.find(tot)+len(tot):b.find(tot)+120]))) else "-"
            dv = dm.group(1) if (dm:=re.search(r'(First Division|Second Division|Third Division|Fail|PCP|Pass with Grace|Detained)',b,re.I)) else "-"
            out.append({"roll":r,"enroll":en,"name":rl[0] if len(rl)>0 else "-","father":rl[1] if len(rl)>1 else "-","mother":rl[2] if len(rl)>2 else "-","rl":rl,**sg,"tot":tot,"cgpa":cg,"div":dv})
    return out

def parse_gs_bytes(pdf_bytes):
    out = []
    for t in _pdf_pages_text(pdf_bytes):
        rm = re.search(r'Roll\s*No\.?\s*:\s*(\d{10,14})', t, re.I)
        if not rm: continue
        sl = sm.group(1).strip() if (sm:=re.search(r'Sl\.?\s*No\.?\s*:\s*([A-Z0-9/\-]+)',t,re.I)) else "MISSING"
        en = em.group(1).strip() if (em:=re.search(r'Enrollment\s*No\.?\s*:\s*(\d{10,16})',t,re.I)) else "-"
        nm = clean(x.group(1)) if (x:=re.search(r'Name\s*of\s*Candidate\s*:\s*(.+)',t,re.I)) else "-"
        mm = clean(x.group(1)) if (x:=re.search(r"Mother'?s\s*Name\s*:\s*(.+)",t,re.I)) else "-"
        fm = clean(x.group(1)) if (x:=re.search(r"Father'?s\s*Name\s*:\s*(.+)",t,re.I)) else "-"
        sg = {f"s{s}":"-" for s in range(1,11)}; cg, dv = "-", "-"
        lns = [x.strip() for x in t.split('\n') if x.strip()]
        for i, l in enumerate(lns):
            if 'RESULT' in l.upper() and 'CGPA' in l.upper() and i+1<len(lns):
                tk = lns[i+1].split(); ri = next((k for k,v in enumerate(tk) if re.search(r'DIV|PASS|FAIL|PCP|PWG',v,re.I)), -1)
                if ri!=-1:
                    dv = tk[ri]; ns = tk[:ri]
                    for s in range(1, 11 if len(ns)>=12 else 9):
                        if s-1 < len(ns): sg[f"s{s}"] = ns[s-1]
                    cg = ns[10] if len(ns)>=12 else (ns[8] if len(ns)>=9 else "-")
                break
        md = "5-Yr(1-10)" if sg["s9"]!="-" else ("Diploma(3-8)" if sg["s1"]=="-" and sg["s3"]!="-" else "Regular(1-8)")
        out.append({"sl":sl,"sls":"OK","roll":rm.group(1).strip(),"enroll":en,"name":nm,"father":fm,"mother":mm,"mode":md,**sg,"cgpa":cg,"div":dv})
    pp, pn, seen = None, None, set()
    for g in out:
        if g["sl"]=="MISSING": g["sls"]="MISSING"
        elif g["sl"] in seen: g["sls"]="DUPLICATE"
        else:
            seen.add(g["sl"])
            if (m:=re.match(r'^(.*?)(\d+)$', g["sl"])):
                px, n = m.group(1), int(m.group(2))
                g["sls"] = f"BREAK(Exp {px}{str(pn+1).zfill(len(m.group(2)))})" if (pp is not None and px==pp and n!=pn+1) else "OK"
                pp, pn = px, n
    return out
@app.route('/')
def idx(): return render_template('index.html')

@app.route('/reset/<k>', methods=['POST'])
def reset_cache(k):
    if k=='t2': CACHE["tr"], CACHE["gs"], CACHE["disc"] = [], [], []
    else: CACHE[f"{k}_years"], CACHE[f"{k}_flow_disc"] = {}, []
    return jsonify({"ok": True})

@app.route('/cut', methods=['POST'])
def cut():
    pb, ef, md = request.files['pdf'].read(), request.files['excel'], request.form.get('mode','include')
    df = pd.read_excel(ef, header=None) if not ef.filename.endswith('.csv') else pd.read_csv(ef, header=None)
    rolls = list(dict.fromkeys([str(v).strip()[:-2] if str(v).strip().endswith('.0') else str(v).strip() for v in df[0].dropna() if not re.search(r'roll',str(v),re.I)]))
    rd, wr, recs, sr = PdfReader(io.BytesIO(pb)), PdfWriter(), [], 1
    for i, pg in enumerate(rd.pages):
        t = pg.extract_text() or ""; fnd = [r for r in rolls if re.search(r'\b'+re.escape(r)+r'\b', t)]
        br = m.group(1).split('FIRST')[0].strip() if (m:=re.search(r'NAME OF BRANCH\s*:\s*(.+)',t,re.I)) else "-"
        if (md=='include' and fnd) or (md=='exclude' and not fnd):
            wr.add_page(pg)
            for r in (fnd if md=='include' else (list(dict.fromkeys(re.findall(r'\b\d{12,13}\b',t))) or [f"P-{i+1}"])):
                lns = [x.strip() for x in t.split('\n') if x.strip()]
                nm = next((clean(lns[k+1]) for k,x in enumerate(lns) if r in x and k+1<len(lns) and clean(lns[k+1])!="-"), "-")
                recs.append({"sr":sr,"roll":r,"name":nm,"branch":br,"sem":"7 & 8","page":i+1}); sr+=1
    with open("out.pdf","wb") as f: wr.write(f)
    pd.DataFrame(recs).to_excel("out.xlsx", index=False)
    return jsonify({"recs": recs})

@app.route('/dl/<k>')
def dl(k):
    if k=='cp': return send_file("out.pdf", as_attachment=True, download_name="Filtered.pdf")
    if k=='ce': return send_file("out.xlsx", as_attachment=True, download_name="Filtered.xlsx")
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        pd.DataFrame([{k:v for k,v in x.items() if k!='rl'} for x in CACHE["gs"]] or [{"Info":"No Data"}]).to_excel(w, sheet_name="Grade Sheet", index=False)
        pd.DataFrame([{k:v for k,v in x.items() if k!='rl'} for x in CACHE["tr"]] or [{"Info":"No Data"}]).to_excel(w, sheet_name="TR", index=False)
        pd.DataFrame(CACHE["disc"] or [{"Status":"100% Matched"}]).to_excel(w, sheet_name="Discrepancy Report", index=False)
    out.seek(0); return send_file(out, as_attachment=True, download_name="TRM_Audit_Report.xlsx")

@app.route('/tr', methods=['POST'])
def tr():
    CACHE["tr"] = parse_tr_bytes(request.files['pdf'].read())
    return jsonify({"cnt": len(CACHE["tr"]), "data": [{k:v for k,v in r.items() if k!='rl'} for r in CACHE["tr"][:80]]})

@app.route('/gs', methods=['POST'])
def gs():
    CACHE["gs"] = parse_gs_bytes(request.files['pdf'].read())
    return jsonify({"cnt": len(CACHE["gs"]), "data": CACHE["gs"][:80]})

@app.route('/match', methods=['POST'])
def match():
    tm, gm, disc = {x["roll"]:x for x in CACHE["tr"]}, {x["roll"]:x for x in CACHE["gs"]}, []
    nd = lambda d: "SECOND" if ("SECOND" in d.upper() or "II-DIV" in d.upper()) else ("THIRD" if ("THIRD" in d.upper() or "III-DIV" in d.upper()) else ("FIRST" if ("FIRST" in d.upper() or "I-DIV" in d.upper()) else d.upper()))
    isf = lambda d: any(k in (d or "").upper() for k in ["FAIL","PCP","DETAINED","INC"])
    for g in CACHE["gs"]:
        iss = [] if g["sls"]=="OK" else [f"Sl.No:{g['sls']}"]
        t = tm.get(g["roll"])
        if not t: iss.append("TR mein nahi mila")
        else:
            _align_tr_names(t, g)
            if isf(t["div"]): iss.append(f"TR mein {t['div']} hai par Grade Sheet print hui hai!")
            for fld, lbl in [("name","Name"),("father","Father"),("mother","Mother"),("enroll","Enroll")]:
                if g[fld]!="-" and t[fld]!="-" and re.sub(r'[^A-Z0-9]','',_norm_n(g[fld]))!=re.sub(r'[^A-Z0-9]','',_norm_n(t[fld])): iss.append(f"{lbl} Mismatch (GS:{g[fld]} | TR:{t[fld]})")
            if g["cgpa"]!="-" and t["cgpa"]!="-" and str(g["cgpa"])!=str(t["cgpa"]): iss.append(f"CGPA (GS:{g['cgpa']} | TR:{t['cgpa']})")
            for s in range(1,11):
                if g[f"s{s}"]!="-" and t[f"s{s}"]!="-" and str(g[f"s{s}"])!=str(t[f"s{s}"]): iss.append(f"Sem{s} SGPA (GS:{g[f's{s}']} | TR:{t[f's{s}']})")
            if not isf(t["div"]) and g["div"]!="-" and t["div"]!="-" and nd(g["div"])!=nd(t["div"]): iss.append(f"Div (GS:{g['div']} | TR:{t['div']})")
        if iss: disc.append({"roll":g["roll"],"name":g["name"],"sl":g["sl"],"iss":" | ".join(iss)})
    for t in CACHE["tr"]:
        if t["roll"] not in gm and not isf(t["div"]): disc.append({"roll":t["roll"],"name":t["name"],"sl":"MISSING GS","iss":f"TR mein PASS ({t['div']}) par Grade Sheet missing"})
    CACHE["disc"] = disc; return jsonify({"cnt": len(disc), "data": disc[:200]})

@app.route('/scan_flow_yr/<kind>', methods=['POST'])
def scan_flow_yr(kind):
    try:
        y = int(request.form.get('year'))
        recs = parse_tr_bytes(request.files['pdf'].read()) if kind=='tr' else parse_gs_bytes(request.files['pdf'].read())
        CACHE[f"{kind}_years"][y] = recs
        return jsonify({"cnt": len(recs), "data": [{k:v for k,v in r.items() if k!='rl'} for r in recs[:80]]})
    except Exception as e:
        return jsonify({"err": str(e), "cnt": 0, "data": []})

@app.route('/dl_flow_yr/<kind>/<int:y>')
def dl_flow_yr(kind, y):
    if kind=='tr': _auto_fix_all_years(CACHE.get('tr_years',{}), sorted([int(k) for k in CACHE.get('tr_years',{}).keys()]))
    rows = [{k:v for k,v in r.items() if k!='rl'} for r in CACHE.get(f"{kind}_years", {}).get(y, [])]
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        pd.DataFrame(rows or [{"Info":"No Data"}]).to_excel(w, sheet_name=f"Year_{y}", index=False)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"{'TR' if kind=='tr' else 'GradeSheet'}_Year_{y}_Report.xlsx")

@app.route('/match_flow/<kind>', methods=['POST'])
def match_flow(kind):
    yr_data = CACHE.get(f"{kind}_years", {})
    sorted_yrs = sorted([int(k) for k in yr_data.keys()])
    if kind=='tr': _auto_fix_all_years(yr_data, sorted_yrs)
    yr_maps = {y: {r["roll"]: r for r in yr_data.get(y, yr_data.get(str(y), []))} for y in sorted_yrs}
    all_rolls = []
    for y in sorted_yrs:
        for r in yr_maps[y].values():
            if r["roll"] not in all_rolls: all_rolls.append(r["roll"])
    disc = []
    for roll in all_rolls:
        iss, base_rec, base_yr, start_yr = [], None, None, None
        for y in sorted_yrs:
            rec = yr_maps[y].get(roll)
            if not rec:
                if base_rec is not None: iss.append(f"Year {base_yr} mein tha par Year {y} mein MISSING hai")
                continue
            if base_rec is None:
                base_rec, base_yr, start_yr = rec, y, y
                if kind=='gs' and rec.get("sls") != "OK": iss.append(f"Year {y} Sl.No: {rec.get('sls')}")
                continue
            if kind=='gs' and rec.get("sls") != "OK": iss.append(f"Year {y} Sl.No: {rec.get('sls')}")
            if kind=='tr': _align_tr_names(rec, base_rec); _align_tr_names(base_rec, rec)
            for fld, lbl in [("name","Name"),("father","Father"),("mother","Mother"),("enroll","Enroll")]:
                if str(base_rec.get(fld,"-"))!="-" and str(rec.get(fld,"-"))!="-" and re.sub(r'[^A-Z0-9]','',_norm_n(base_rec[fld]))!=re.sub(r'[^A-Z0-9]','',_norm_n(rec[fld])):
                    iss.append(f"Y{base_yr}->Y{y} {lbl} Mismatch ({base_rec[fld]} -> {rec[fld]})")
            for s in range(1, 11):
                prev_sg, curr_sg = str(base_rec.get(f"s{s}","-")), str(rec.get(f"s{s}","-"))
                if prev_sg != "-" and curr_sg != "-" and prev_sg != curr_sg:
                    iss.append(f"Y{base_yr}->Y{y} Sem{s} SGPA Mismatch ({prev_sg} -> {curr_sg})")
                elif prev_sg != "-" and curr_sg == "-":
                    iss.append(f"Y{base_yr} ka Sem{s} SGPA ({prev_sg}) Year {y} mein carry-forward nahi hua")
            base_rec, base_yr = rec, y
        if iss:
            st_name = next((yr_maps[y][roll]["name"] for y in sorted_yrs if roll in yr_maps[y]), "-")
            disc.append({"roll": roll, "name": st_name, "start_yr": start_yr, "iss": " | ".join(iss)})
    CACHE[f"{kind}_flow_disc"] = disc
    previews = {str(y): {"cnt": len(yr_data[y]), "rows": [{k:v for k,v in r.items() if k!='rl'} for r in yr_data[y][:80]]} for y in sorted_yrs}
    return jsonify({"cnt": len(disc), "data": disc[:200], "previews": previews})

@app.route('/dl_flow_all/<kind>')
def dl_flow_all(kind):
    yr_data, disc = CACHE.get(f"{kind}_years", {}), CACHE.get(f"{kind}_flow_disc", [])
    sorted_yrs = sorted([int(k) for k in yr_data.keys()])
    if kind=='tr': _auto_fix_all_years(yr_data, sorted_yrs)
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        for y in sorted_yrs:
            rows = [{k:v for k,v in r.items() if k!='rl'} for r in yr_data.get(y, yr_data.get(str(y), []))]
            pd.DataFrame(rows or [{"Info":"No Data"}]).to_excel(w, sheet_name=f"Year_{y}", index=False)
        pd.DataFrame(disc or [{"Status":"100% Flow Matched"}]).to_excel(w, sheet_name="Flow Discrepancy", index=False)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"MultiYear_{'TR' if kind=='tr' else 'GS'}_Complete_Audit.xlsx")

@app.route('/store/list')
def store_list():
    res = {"t2": [], "tr": [], "gs": []}
    for fn in sorted(os.listdir(STORE_DIR)):
        for k in res:
            if fn.startswith(k + "__") and fn.endswith(".json"): res[k].append(fn[len(k)+2:-5])
    return jsonify(res)

@app.route('/store/save/<k>', methods=['POST'])
def store_save(k):
    nm = re.sub(r'[^A-Za-z0-9_\- ]', '', request.json.get('name','')).strip()
    if not nm: return jsonify({"msg": "Invalid Name"})
    payload = {"tr": CACHE["tr"], "gs": CACHE["gs"], "disc": CACHE["disc"]} if k=='t2' else {"years": CACHE[f"{k}_years"], "disc": CACHE[f"{k}_flow_disc"]}
    with open(os.path.join(STORE_DIR, f"{k}__{nm}.json"), "w", encoding="utf-8") as f: json.dump(payload, f)
    return jsonify({"msg": f"Saved Successfully: {nm}"})

@app.route('/store/load/<k>', methods=['POST'])
def store_load(k):
    nm = request.json.get('name','')
    fp = os.path.join(STORE_DIR, f"{k}__{nm}.json")
    if not os.path.exists(fp): return jsonify({"ok": False, "msg": "File not found"})
    with open(fp, "r", encoding="utf-8") as f: d = json.load(f)
    if k=='t2':
        CACHE["tr"], CACHE["gs"], CACHE["disc"] = d.get("tr",[]), d.get("gs",[]), d.get("disc",[])
        return jsonify({"ok": True, **d})
    else:
        yrs = {int(yr): rows for yr, rows in d.get("years", {}).items()}
        CACHE[f"{k}_years"], CACHE[f"{k}_flow_disc"] = yrs, d.get("disc",[])
        return jsonify({"ok": True, "years": yrs, "disc": d.get("disc",[])})

@app.route('/store/del/<k>', methods=['POST'])
def store_del(k):
    nm = request.json.get('name','')
    fp = os.path.join(STORE_DIR, f"{k}__{nm}.json")
    if os.path.exists(fp): os.remove(fp)
    return jsonify({"ok": True})

if __name__=='__main__':
    import webbrowser; webbrowser.open("http://127.0.0.1:5000"); app.run(port=5000, debug=False, threaded=True)

