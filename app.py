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
SESSION_DIR = "Session_Cache"
os.makedirs(STORE_DIR, exist_ok=True)
os.makedirs(SESSION_DIR, exist_ok=True)

def _load_cache():
    fp = os.path.join(SESSION_DIR, "active_state.json")
    default = {"tr": [], "gs": [], "disc": [], "tr_years": {}, "tr_flow_disc": [], "gs_years": {}, "gs_flow_disc": []}
    if os.path.exists(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
                for k in ["tr_years", "gs_years"]:
                    if isinstance(data.get(k), dict):
                        data[k] = {int(yr): rows for yr, rows in data[k].items()}
                default.update(data)
        except Exception:
            pass
    return default

def _save_cache(cache_obj):
    fp = os.path.join(SESSION_DIR, "active_state.json")
    with open(fp, "w", encoding="utf-8") as f:
        json.dump(cache_obj, f)

def _pdf_pages_text(pdf_bytes):
    if fitz:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        return [p.get_text("text") or "" for p in doc]
    return [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages]

def _norm_n(x):
    return re.sub(r'\s+', ' ', re.sub(r'\(.*?\)', '', str(x or ''), flags=re.S)).strip().upper()

def _extract_bracket_note(raw_list):
    joined = " ".join([str(x or '').strip() for x in raw_list if str(x or '').strip()])
    notes = []
    for m in re.findall(r'\(([^)]+)\)', joined, flags=re.S):
        val = re.sub(r'\s+', ' ', m).strip()
        if val and val not in notes:
            notes.append(f"({val})")
    return ", ".join(notes) if notes else "-"

def clean(s):
    if not s: return "-"
    s = re.sub(r'\(.*?\)', ' ', s, flags=re.S)
    s = re.split(r'\b(?:Sl\.?\s*No\.?|Roll\s*No\.?|Session|Mother|Father|Enrollment)\b', s, flags=re.I)[0]
    s = re.sub(r'\b(?:First\s+Division|Second\s+Division|Third\s+Division|Pass\s+with\s+Grace|Division|REGULAR|EX|BACK|COP|OP|PASS|FAIL|PCP|PWG|DROP\s*OUT|DROPOUT|DETAINED|ELECTIVES|MOOCS|BCCA|RESULT|[A-F][+]?)\b', ' ', s, flags=re.I)
    return re.sub(r'\s+', ' ', re.sub(r'[\d\-_.:]+', ' ', s)).strip() or "-"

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

def _extract_left_col_lines(page, roll_str):
    words = page.get_text("words")
    r_word = next((w for w in words if roll_str in w[4]), None)
    if not r_word: return []
    rx0, ry0 = r_word[0], r_word[1]
    # Collect words directly below Roll No in the same left column (x within +-85px, y within +12 to +95px)
    col_words = [w for w in words if (rx0 - 65) <= w[0] <= (rx0 + 115) and (ry0 + 5) <= w[1] <= (ry0 + 95)]
    col_words.sort(key=lambda w: (round(w[1] / 5), w[0]))
    lines, curr_y, curr_line = [], None, []
    for w in col_words:
        if curr_y is None or abs(w[1] - curr_y) <= 5:
            curr_line.append(w[4])
            curr_y = w[1] if curr_y is None else curr_y
        else:
            lines.append(" ".join(curr_line))
            curr_line, curr_y = [w[4]], w[1]
    if curr_line: lines.append(" ".join(curr_line))
    return lines

def parse_tr_bytes(pdf_bytes):
    out = []
    doc = fitz.open(stream=pdf_bytes, filetype="pdf") if fitz else None
    pages_txt = [p.get_text("text") or "" for p in doc] if doc else [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf_bytes)).pages]
    for p_idx, t in enumerate(pages_txt):
        rolls_in_page = list(dict.fromkeys(re.findall(r'\b(\d{12,13})\b', t)))
        for idx_r, r in enumerate(rolls_in_page):
            start_pos = t.find(r)
            next_pos = t.find(rolls_in_page[idx_r+1], start_pos+12) if idx_r+1 < len(rolls_in_page) else start_pos+2200
            b = t[start_pos:min(next_pos, start_pos+2200)]
            em = re.search(r'\b(\d{15})\b', b)
            en = em.group(1) if em else "-"
            # First try spatial column extraction (100% immune to table number interleaving)
            raw_lines = _extract_left_col_lines(doc[p_idx], r) if doc else []
            if not raw_lines:
                head_txt = b[:em.start()] if em else b[:450]
                raw_lines = [x.strip() for x in head_txt.split('\n')[1:8] if x.strip()]
            # Filter out enrollment number and merge broken bracket lines like "(DROP\nOUT)"
            filtered_raw = [x for x in raw_lines if not re.fullmatch(r'\d{12,16}', x.strip()) and not re.match(r'^(?:COP|OP|ELECTIVES|YR-I)\b', x.strip(), re.I)]
            merged_txt = re.sub(r'\(([^)\n]*)\n\s*([^(\n]*)\)', r'(\1 \2)', "\n".join(filtered_raw))
            merged_lines = [x.strip() for x in merged_txt.split('\n') if x.strip()]
            bracket_note = _extract_bracket_note(merged_lines)
            raw_name_line = next((x for x in merged_lines if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3), "-")
            rl = [clean(x) for x in merged_lines if len(re.sub(r'[^A-Za-z]','',clean(x))) >= 3]
            sg = {f"s{s}": (f"{float(m.group(1)):.2f}" if (m:=re.search(rf'SGPA{s}\s*[-:]?\s*(\d+\.\d+)',b,re.I)) else "-") for s in range(1,11)}
            tot = tm.group(1) if (tm:=re.search(r'\b(\d{3,4}/\d{3,4})\b',b)) else "-"
            cg = cm.group(1) if (tm and (cm:=re.search(r'\b(\d+\.\d{2})\b',b[b.find(tot)+len(tot):b.find(tot)+120]))) else (cm2.group(1) if (cm2:=re.search(r'CGPA\s*[-:]?\s*(\d+\.\d{2})',b,re.I)) else "-")
            dv = dm.group(1) if (dm:=re.search(r'(First Division|Second Division|Third Division|Pass with Grace|Pass|Fail|PCP|Detained|INC|W/H)',b,re.I)) else "-"
            gr = gm.group(1).upper() if (gm:=re.search(r'(?:Grade|GR)\s*[-:]?\s*([A-F][+]?|O|P|F)\b',b,re.I)) else "-"
            mc_codes = re.findall(r'MOOCs?\s*:\s*([A-Z0-9,\s]+?)(?:\s+BCCA|\n|$)', b, re.I)
            mc_clean = ", ".join([re.sub(r'\s+', ' ', c).strip(' ,') for c in mc_codes if c.strip(' ,')])
            mc = mc_clean if mc_clean else ("Pending/NA" if re.search(r'MOOCs?\s*:', b, re.I) else "-")
            out.append({
                "roll": r, "enroll": en,
                "name": rl[0] if len(rl)>0 else "-",
                "raw_name": raw_name_line,
                "bracket_note": bracket_note,
                "father": rl[1] if len(rl)>1 else "-",
                "mother": rl[2] if len(rl)>2 else "-",
                "rl": rl, **sg,
                "tot": tot, "cgpa": cg, "grade": gr, "moocs": mc[:45], "div": dv
            })
    return out
def parse_gs_bytes(pdf_bytes):
    out = []
    for t in _pdf_pages_text(pdf_bytes):
        rm = re.search(r'Roll\s*No\.?\s*:\s*(\d{10,14})', t, re.I)
        if not rm: continue
        sl = sm.group(1).strip() if (sm:=re.search(r'Sl\.?\s*No\.?\s*:\s*([A-Z0-9/\-]+)',t,re.I)) else "MISSING"
        en = em.group(1).strip() if (em:=re.search(r'Enrollment\s*No\.?\s*:\s*(\d{10,16})',t,re.I)) else "-"
        raw_nm = x.group(1).strip() if (x:=re.search(r'Name\s*of\s*Candidate\s*:\s*(.+)',t,re.I)) else "-"
        raw_mm = x.group(1).strip() if (x:=re.search(r"Mother'?s\s*Name\s*:\s*(.+)",t,re.I)) else "-"
        raw_fm = x.group(1).strip() if (x:=re.search(r"Father'?s\s*Name\s*:\s*(.+)",t,re.I)) else "-"
        bracket_note = _extract_bracket_note([raw_nm, raw_fm, raw_mm])
        nm, mm, fm = clean(raw_nm), clean(raw_mm), clean(raw_fm)
        sg = {f"s{s}":"-" for s in range(1,11)}; cg, dv = "-", "-"
        tot = tm.group(1) if (tm:=re.search(r'\b(\d{3,4}/\d{3,4})\b',t)) else "-"
        gr = gm.group(1).upper() if (gm:=re.search(r'(?:Grade|GR)\s*[-:]?\s*([A-F][+]?|O|P|F)\b',t,re.I)) else "-"
        mc_codes = re.findall(r'MOOCs?\s*:\s*([A-Z0-9,\s]+?)(?:\s+BCCA|\n|$)', t, re.I)
        mc_clean = ", ".join([re.sub(r'\s+', ' ', c).strip(' ,') for c in mc_codes if c.strip(' ,')])
        mc = mc_clean if mc_clean else ("Pending/NA" if re.search(r'MOOCs?\s*:', t, re.I) else "-")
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
        out.append({
            "sl":sl,"sls":"OK","roll":rm.group(1).strip(),"enroll":en,
            "name":nm,"raw_name":raw_nm,"bracket_note":bracket_note,
            "father":fm,"mother":mm,"mode":md,**sg,
            "tot":tot,"cgpa":cg,"grade":gr,"moocs":mc[:45],"div":dv
        })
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
    CACHE = _load_cache()
    if k=='t2': CACHE["tr"], CACHE["gs"], CACHE["disc"] = [], [], []
    else: CACHE[f"{k}_years"], CACHE[f"{k}_flow_disc"] = {}, []
    _save_cache(CACHE)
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
    CACHE = _load_cache()
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        pd.DataFrame([{k:v for k,v in x.items() if k!='rl'} for x in CACHE["gs"]] or [{"Info":"No Data"}]).to_excel(w, sheet_name="Grade Sheet", index=False)
        pd.DataFrame([{k:v for k,v in x.items() if k!='rl'} for x in CACHE["tr"]] or [{"Info":"No Data"}]).to_excel(w, sheet_name="TR", index=False)
        pd.DataFrame(CACHE["disc"] or [{"Status":"100% Matched"}]).to_excel(w, sheet_name="Discrepancy Report", index=False)
    out.seek(0); return send_file(out, as_attachment=True, download_name="TRM_Audit_Report.xlsx")

@app.route('/tr', methods=['POST'])
def tr():
    CACHE = _load_cache()
    CACHE["tr"] = parse_tr_bytes(request.files['pdf'].read())
    _save_cache(CACHE)
    return jsonify({"cnt": len(CACHE["tr"]), "data": [{k:v for k,v in r.items() if k!='rl'} for r in CACHE["tr"]]})

@app.route('/gs', methods=['POST'])
def gs():
    CACHE = _load_cache()
    CACHE["gs"] = parse_gs_bytes(request.files['pdf'].read())
    _save_cache(CACHE)
    return jsonify({"cnt": len(CACHE["gs"]), "data": CACHE["gs"]})

@app.route('/match', methods=['POST'])
def match():
    CACHE = _load_cache()
    tm, gm, disc = {x["roll"]:x for x in CACHE["tr"]}, {x["roll"]:x for x in CACHE["gs"]}, []
    nd = lambda d: "SECOND" if ("SECOND" in d.upper() or "II-DIV" in d.upper()) else ("THIRD" if ("THIRD" in d.upper() or "III-DIV" in d.upper()) else ("FIRST" if ("FIRST" in d.upper() or "I-DIV" in d.upper()) else d.upper()))
    isf = lambda d: any(k in (d or "").upper() for k in ["FAIL","PCP","DETAINED","INC"])
    for g in CACHE["gs"]:
        iss = [] if g["sls"]=="OK" else [f"Sl.No:{g['sls']}"]
        if g.get("bracket_note", "-") != "-": iss.append(f"CHECK NAME (Bracket): {g['raw_name']}")
        t = tm.get(g["roll"])
        if not t: iss.append("TR mein nahi mila")
        else:
            if t.get("bracket_note", "-") != "-": iss.append(f"TR CHECK NAME (Bracket): {t['raw_name']}")
            _align_tr_names(t, g)
            if isf(t["div"]): iss.append(f"TR mein {t['div']} hai par Grade Sheet print hui hai!")
            for fld, lbl in [("name","Name"),("father","Father"),("mother","Mother"),("enroll","Enroll")]:
                if g[fld]!="-" and t[fld]!="-" and re.sub(r'[^A-Z0-9]','',_norm_n(g[fld]))!=re.sub(r'[^A-Z0-9]','',_norm_n(t[fld])): iss.append(f"{lbl} Mismatch (GS:{g[fld]} | TR:{t[fld]})")
            if g["cgpa"]!="-" and t["cgpa"]!="-" and str(g["cgpa"])!=str(t["cgpa"]): iss.append(f"CGPA (GS:{g['cgpa']} | TR:{t['cgpa']})")
            for s in range(1,11):
                if g[f"s{s}"]!="-" and t[f"s{s}"]!="-" and str(g[f"s{s}"])!=str(t[f"s{s}"]): iss.append(f"Sem{s} SGPA (GS:{g[f's{s}']} | TR:{t[f's{s}']})")
            if not isf(t["div"]) and g["div"]!="-" and t["div"]!="-" and nd(g["div"])!=nd(t["div"]): iss.append(f"Div (GS:{g['div']} | TR:{t['div']})")
        if iss: disc.append({"roll":g["roll"],"name":g["raw_name"] if g.get("bracket_note","-")!="-" else g["name"],"sl":g["sl"],"iss":" | ".join(iss)})
    for t in CACHE["tr"]:
        if t["roll"] not in gm and not isf(t["div"]):
            b_msg = f" [CHECK NAME: {t['raw_name']}]" if t.get("bracket_note","-")!="-" else ""
            disc.append({"roll":t["roll"],"name":t["raw_name"] if t.get("bracket_note","-")!="-" else t["name"],"sl":"MISSING GS","iss":f"TR mein PASS ({t['div']}) par Grade Sheet missing{b_msg}"})
    CACHE["disc"] = disc
    _save_cache(CACHE)
    return jsonify({"cnt": len(disc), "data": disc})

@app.route('/scan_flow_yr/<kind>', methods=['POST'])
def scan_flow_yr(kind):
    try:
        CACHE = _load_cache()
        y = int(request.form.get('year'))
        recs = parse_tr_bytes(request.files['pdf'].read()) if kind=='tr' else parse_gs_bytes(request.files['pdf'].read())
        CACHE[f"{kind}_years"][y] = recs
        _save_cache(CACHE)
        return jsonify({"cnt": len(recs), "data": [{k:v for k,v in r.items() if k!='rl'} for r in recs]})
    except Exception as e:
        return jsonify({"err": str(e), "cnt": 0, "data": []})

@app.route('/dl_flow_yr/<kind>/<int:y>')
def dl_flow_yr(kind, y):
    CACHE = _load_cache()
    if kind=='tr': _auto_fix_all_years(CACHE.get('tr_years',{}), sorted([int(k) for k in CACHE.get('tr_years',{}).keys()]))
    rows = [{k:v for k,v in r.items() if k!='rl'} for r in CACHE.get(f"{kind}_years", {}).get(y, [])]
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        pd.DataFrame(rows or [{"Info":"No Data"}]).to_excel(w, sheet_name=f"Year_{y}", index=False)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name=f"{'TR' if kind=='tr' else 'GradeSheet'}_Year_{y}_Report.xlsx")

@app.route('/match_flow/<kind>', methods=['POST'])
def match_flow(kind):
    CACHE = _load_cache()
    yr_data = CACHE.get(f"{kind}_years", {})
    sorted_yrs = sorted([int(k) for k in yr_data.keys()])
    if kind=='tr': _auto_fix_all_years(yr_data, sorted_yrs)
    yr_maps = {y: {r["roll"]: r for r in yr_data.get(y, yr_data.get(str(y), []))} for y in sorted_yrs}
    all_rolls = []
    for y in sorted_yrs:
        for r in yr_maps[y].values():
            if r["roll"] not in all_rolls: all_rolls.append(r["roll"])
    full_flow_list, disc_only = [], []
    first_yr = sorted_yrs[0] if sorted_yrs else 1
    for roll in all_rolls:
        iss, base_rec, base_yr, start_yr = [], None, None, None
        bracket_alerts, present_yrs, last_rec = [], [], None
        for y in sorted_yrs:
            rec = yr_maps[y].get(roll)
            if not rec:
                if base_rec is not None: iss.append(f"Year {base_yr} mein tha par Year {y} mein MISSING hai")
                continue
            present_yrs.append(f"Y{y}")
            last_rec = rec
            br_note = rec.get("bracket_note") or _extract_bracket_note([rec.get("name",""), rec.get("raw_name","")])
            if br_note != "-": bracket_alerts.append(f"Y{y}: {rec.get('raw_name') or rec.get('name')}")
            if base_rec is None:
                base_rec, base_yr, start_yr = rec, y, y
                if y > first_yr:
                    entry_type = "Lateral Entry (90xx)" if str(roll)[8:10]=="90" else "Ex/Readmission/Branch Change"
                    iss.append(f"NEW ENTRY ({entry_type}): Year {y} se start hua hai (Year {first_yr} mein nahi tha)")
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
        if bracket_alerts: iss.insert(0, f"CHECK NAME (Bracket): {' | '.join(bracket_alerts)}")
        if iss:
            row_color = "red"
            if bracket_alerts: flow_tag = "Check Name () + Discrepancy"
            elif start_yr and start_yr > first_yr: flow_tag = f"Started in Year {start_yr} (Lateral/Extra)"
            else: flow_tag = "Missing / Data Mismatch"
        else:
            row_color, flow_tag = "green", "Matched (Year 1 to Final)"
        sgpa_summary = " | ".join([f"S{s}:{last_rec.get(f's{s}')}" for s in range(1,11) if last_rec and last_rec.get(f"s{s}", "-") != "-"]) or "-"
        disp_name = (last_rec.get("raw_name") or last_rec.get("name")) if (last_rec and bracket_alerts) else (last_rec.get("name","-") if last_rec else "-")
        row_obj = {
            "roll": roll, "name": disp_name,
            "check_name": " | ".join(bracket_alerts) if bracket_alerts else "OK",
            "start_yr": f"Year {start_yr}" if start_yr else "-",
            "years_present": " -> ".join(present_yrs),
            "flow_status": flow_tag, "row_color": row_color,
            "sgpa_all": sgpa_summary,
            "cgpa": last_rec.get("cgpa", "-") if last_rec else "-",
            "tot": last_rec.get("tot", "-") if last_rec else "-",
            "grade": last_rec.get("grade", "-") if last_rec else "-",
            "moocs": last_rec.get("moocs", "-") if last_rec else "-",
            "result_status": last_rec.get("div", "-") if last_rec else "-",
            "iss": " | ".join(iss) if iss else "All Clear (100% Matched)"
        }
        full_flow_list.append(row_obj)
        if iss: disc_only.append(row_obj)
    CACHE[f"{kind}_flow_disc"] = full_flow_list
    _save_cache(CACHE)
    summary_stats = {
        "year_counts": {f"Year {y}": len(yr_data[y]) for y in sorted_yrs},
        "total_unique": len(full_flow_list),
        "green_cnt": sum(1 for x in full_flow_list if x["row_color"] == "green"),
        "blue_cnt": sum(1 for x in full_flow_list if x["start_yr"] != f"Year {first_yr}"),
        "red_cnt": sum(1 for x in full_flow_list if x["row_color"] == "red"),
        "bracket_cnt": sum(1 for x in full_flow_list if x["check_name"] != "OK")
    }
    previews = {str(y): {"cnt": len(yr_data[y]), "rows": [{k:v for k,v in r.items() if k!='rl'} for r in yr_data[y]]} for y in sorted_yrs}
    return jsonify({"cnt": len(disc_only), "data": full_flow_list, "summary": summary_stats, "previews": previews})

@app.route('/dl_flow_all/<kind>')
def dl_flow_all(kind):
    CACHE = _load_cache()
    yr_data, flow_rows = CACHE.get(f"{kind}_years", {}), CACHE.get(f"{kind}_flow_disc", [])
    sorted_yrs = sorted([int(k) for k in yr_data.keys()])
    if kind=='tr': _auto_fix_all_years(yr_data, sorted_yrs)
    out = io.BytesIO()
    with pd.ExcelWriter(out, engine='openpyxl') as w:
        clean_flow = [{k:v for k,v in r.items() if k!='row_color'} for r in flow_rows]
        pd.DataFrame(clean_flow or [{"Info":"No Flow Data Scanned Yet"}]).to_excel(w, sheet_name="Complete_Flow_Audit", index=False)
        only_issues = [r for r in clean_flow if r.get("iss") != "All Clear (100% Matched)"]
        pd.DataFrame(only_issues or [{"Status":"100% Flow Matched"}]).to_excel(w, sheet_name="Only_Discrepancy_Alerts", index=False)
        for y in sorted_yrs:
            rows = [{k:v for k,v in r.items() if k!='rl'} for r in yr_data.get(y, yr_data.get(str(y), []))]
            pd.DataFrame(rows or [{"Info":"No Data"}]).to_excel(w, sheet_name=f"Year_{y}", index=False)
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
    CACHE = _load_cache()
    nm = re.sub(r'[^A-Za-z0-9_\- ]', '', request.json.get('name','')).strip()
    if not nm: return jsonify({"msg": "Invalid Name"})
    payload = {"tr": CACHE["tr"], "gs": CACHE["gs"], "disc": CACHE["disc"]} if k=='t2' else {"years": CACHE[f"{k}_years"], "disc": CACHE[f"{k}_flow_disc"]}
    with open(os.path.join(STORE_DIR, f"{k}__{nm}.json"), "w", encoding="utf-8") as f: json.dump(payload, f)
    return jsonify({"msg": f"Saved Successfully: {nm}"})

@app.route('/store/load/<k>', methods=['POST'])
def store_load(k):
    CACHE = _load_cache()
    nm = request.json.get('name','')
    fp = os.path.join(STORE_DIR, f"{k}__{nm}.json")
    if not os.path.exists(fp): return jsonify({"ok": False, "msg": "File not found"})
    with open(fp, "r", encoding="utf-8") as f: d = json.load(f)
    if k=='t2':
        CACHE["tr"], CACHE["gs"], CACHE["disc"] = d.get("tr",[]), d.get("gs",[]), d.get("disc",[])
        _save_cache(CACHE)
        return jsonify({"ok": True, **d})
    else:
        yrs = {int(yr): rows for yr, rows in d.get("years", {}).items()}
        CACHE[f"{k}_years"], CACHE[f"{k}_flow_disc"] = yrs, d.get("disc",[])
        _save_cache(CACHE)
        return jsonify({"ok": True, "years": yrs, "disc": d.get("disc",[])})

@app.route('/store/del/<k>', methods=['POST'])
def store_del(k):
    nm = request.json.get('name','')
    fp = os.path.join(STORE_DIR, f"{k}__{nm}.json")
    if os.path.exists(fp): os.remove(fp)
    return jsonify({"ok": True})

if __name__=='__main__':
    import webbrowser; webbrowser.open("http://127.0.0.1:5000"); app.run(port=5000, debug=False, threaded=True)
