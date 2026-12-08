import streamlit as st, requests, pandas as pd, unicodedata, difflib, math, os, datetime

st.set_page_config(page_title="BetAnalyzer NBA V2.1", layout="wide")

# --- SEGURIDAD ---
APP_USER = st.secrets.get("APP_USER")
APP_PASS = st.secrets.get("APP_PASS")
ODDS_API_KEY = st.secrets.get("ODDS_API_KEY", "")

if not APP_USER or not APP_PASS:
    st.error("⚠️ Configura APP_USER y APP_PASS en Secrets.")
    st.stop()

if "auth" not in st.session_state: st.session_state.auth = False
def login():
    st.title("🏀 BetAnalyzer NBA V2.1")
    u = st.text_input("Usuario"); p = st.text_input("Clave", type="password")
    if st.button("Entrar"):
        if u == APP_USER and p == APP_PASS:
            st.session_state.auth = True; st.rerun()
        else: st.error("Usuario o clave incorrectos")
if not st.session_state.auth: login(); st.stop()

# --- UTILIDADES MATEMÁTICAS ---
def normalize(t): return unicodedata.normalize('NFD', t).encode('ascii','ignore').decode('ascii').lower()
def norm_cdf(z): return 0.5 * (1 + math.erf(z / math.sqrt(2)))
def prob_over(total_esp, linea, sd=13.8): return round(norm_cdf((total_esp-linea)/sd)*100, 1)
def prob_gana(diff_esp, sd=11.8): return round(norm_cdf(diff_esp/sd)*100, 1)
def prob_cubre(diff_esp, spread, sd=11.8): return round(norm_cdf((diff_esp-spread)/sd)*100, 1)
def valor_y_kelly(prob_pct, cuota):
    if not cuota or cuota <= 1: return -100, 0
    p = prob_pct/100
    ev = (p*cuota-1)*100
    kelly = max(0, (p*cuota-1)/(cuota-1))*100
    return round(ev,1), round(kelly,1)

# --- EQUIPOS NBA ---
@st.cache_data(ttl=86400)
def load_nba_teams():
    all_t=[]
    try:
        r=requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams",timeout=12)
        if r.status_code==200:
            for tm in r.json().get("sports",[{}])[0].get("leagues",[{}])[0].get("teams",[]):
                t=tm["team"]
                all_t.append({"id":t["id"],"name":t["displayName"],"short":t.get("abbreviation",""),
                              "search_key":normalize(t["displayName"]+" "+t.get("abbreviation",""))})
    except: pass
    return all_t
NBA_TEAMS=load_nba_teams()
st.sidebar.success(f"✅ {len(NBA_TEAMS)} equipos NBA")
st.sidebar.caption("V2.1 | Lesiones Auto + Cuotas Reales + EV")

def buscar_nba(q):
    if not q or len(q)<2: return []
    qn=normalize(q)
    res=[t for t in NBA_TEAMS if qn in t["search_key"]]
    if not res:
        close=difflib.get_close_matches(q,[t["name"] for t in NBA_TEAMS],n=8,cutoff=0.35)
        res=[t for t in NBA_TEAMS if t["name"] in close]
    return res[:10]

# --- V2.1 NUEVO: LESIONES AUTOMÁTICAS ESPN ---
@st.cache_data(ttl=1800) # 30 min
def get_lesiones_nba():
    """Devuelve dict: {nombre_equipo: [(jugador, status, ppg_estimado, impacto)]}"""
    lesiones={}
    try:
        r=requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries",timeout=12)
        if r.status_code!=200: return {}
        data=r.json()
        # ESPN devuelve injuries por equipo
        for team_inj in data.get("injuries",[]):
            team_name=team_inj.get("team",{}).get("displayName","")
            lista=[]
            for inj in team_inj.get("injuries",[]):
                atleta=inj.get("athlete",{})
                nombre=atleta.get("displayName","?")
                status=inj.get("status","?") # Out, Doubtful, Questionable, Day-To-Day
                detalle=inj.get("details",{}).get("type","") or inj.get("longComment","")
                # Estimar impacto: buscamos PPG del jugador en otra llamada rápida, si falla usamos 8 por defecto para Out
                # Para no saturar, usamos heurística por status
                if status.lower() in ["out","out for season","season"]:
                    impacto_base=10.0
                    prob_juega=0
                elif status.lower() in ["doubtful"]:
                    impacto_base=7.0
                    prob_juega=0.25
                elif status.lower() in ["questionable","day-to-day","day to day"]:
                    impacto_base=4.0
                    prob_juega=0.5
                else:
                    impacto_base=2.0
                    prob_juega=0.75
                # Impacto real = impacto * (1 - prob_juega)
                impacto=round(impacto_base*(1-prob_juega),1)
                lista.append({"jugador":nombre,"status":status,"detalle":detalle,"impacto_pts":impacto,"prob_juega":prob_juega})
            if lista:
                lesiones[team_name]=lista
        return lesiones
    except Exception as e:
        return {}

@st.cache_data(ttl=900)
def get_ppg_jugador(atleta_id):
    try:
        r=requests.get(f"https://site.api.espn.com/apis/common/fantasy/v2/sports/basketball/nba/athletes/{atleta_id}/stats",timeout=8)
        return 0
    except: return 0

# --- V2.1 NUEVO: CUOTAS REALES THE ODDS API ---
@st.cache_data(ttl=600) # 10 min, las cuotas cambian
def get_cuotas_reales():
    """Trae cuotas NBA de casas reales. Devuelve dict por partido."""
    if not ODDS_API_KEY:
        return {}, "Sin API Key - Usa cuotas manuales"
    try:
        url="https://api.the-odds-api.com/v4/sports/basketball_nba/odds"
        params={"apiKey":ODDS_API_KEY,"regions":"us","markets":"h2h,spreads,totals","oddsFormat":"decimal","bookmakers":"draftkings,fanduel,betmgm,pointsbetus,betrivers"}
        r=requests.get(url,params=params,timeout=15)
        if r.status_code!=200:
            return {}, f"Error Odds API {r.status_code}: {r.text[:100]}"
        cuotas={}
        for game in r.json():
            home=game.get("home_team",""); away=game.get("away_team","")
            key=f"{home} vs {away}"
            mejor={"h2h_home":0,"h2h_away":0,"spread_home":0,"total_over":0,"total_line":220.5,"spread_line":-5.5,"casa_h2h":"","casa_total":""}
            for book in game.get("bookmakers",[]):
                casa=book.get("title","")
                for market in book.get("markets",[]):
                    if market["key"]=="h2h":
                        for o in market["outcomes"]:
                            if o["name"]==home and o["price"]>mejor["h2h_home"]:
                                mejor["h2h_home"]=o["price"]; mejor["casa_h2h"]=casa
                            if o["name"]==away and o["price"]>mejor["h2h_away"]:
                                mejor["h2h_away"]=o["price"]
                    if market["key"]=="spreads":
                        for o in market["outcomes"]:
                            if o["name"]==home:
                                mejor["spread_home"]=o["price"]; mejor["spread_line"]=o.get("point",-5.5)
                    if market["key"]=="totals":
                        for o in market["outcomes"]:
                            if o["name"]=="Over" and o["price"]>mejor["total_over"]:
                                mejor["total_over"]=o["price"]; mejor["total_line"]=o.get("point",220.5); mejor["casa_total"]=casa
            cuotas[key]=mejor
            # También clave inversa por si ESPN usa otro orden
            cuotas[f"{away} vs {home}"]=mejor
        return cuotas, f"✅ {len(cuotas)//2} partidos con cuotas reales"
    except Exception as e:
        return {}, f"Error: {e}"

# --- STATS EQUIPO (V2.0) ---
@st.cache_data(ttl=3600)
def get_nba_stats(team):
    try:
        r=requests.get(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{team['id']}/schedule",timeout=12)
        pts_for=pts_against=pace_est=c=w=l=0; pts_for_home=pts_for_away=0; ch=ca=0
        if r.status_code==200:
            for ev in reversed(r.json().get("events",[])):
                try:
                    comp=ev.get("competitions",[{}])[0]
                    if not comp.get("status",{}).get("type",{}).get("completed"): continue
                    comps=comp.get("competitors",[])
                    if len(comps)<2: continue
                    hs=int(comps[0].get("score",0)); aw=int(comps[1].get("score",0))
                    if hs==0 and aw==0: continue
                    is_home=str(comps[0].get("id"))==str(team["id"])
                    my=hs if is_home else aw; opp=aw if is_home else hs
                    pts_for+=my; pts_against+=opp; pace_est+=hs+aw; c+=1
                    if is_home: pts_for_home+=my; ch+=1
                    else: pts_for_away+=my; ca+=1
                    if my>opp: w+=1
                    else: l+=1
                    if c>=20: break
                except: continue
        if c==0:
            return {"ppg":113.0,"opp":113.0,"pace":226.0,"ppg_home":115.0,"ppg_away":111.0,"w":10,"l":10,"win_pct":50,"pj":0,"source":"Estimado"}
        LIGA=113.0
        ppg=0.7*(pts_for/c)+0.3*LIGA; opp=0.7*(pts_against/c)+0.3*LIGA
        ppg_h=0.7*(pts_for_home/ch if ch>0 else pts_for/c+2)+0.3*(LIGA+1.5)
        ppg_a=0.7*(pts_for_away/ca if ca>0 else pts_for/c-2)+0.3*(LIGA-1.5)
        return {"ppg":round(ppg,1),"opp":round(opp,1),"pace":round(pace_est/c,1),"ppg_home":round(ppg_h,1),"ppg_away":round(ppg_a,1),"w":w,"l":l,"win_pct":round(w/c*100),"pj":c,"source":f"{c}PJ {w}W-{l}L PPG {ppg:.1f}"}
    except:
        return {"ppg":113.0,"opp":113.0,"pace":226.0,"ppg_home":115.0,"ppg_away":111.0,"w":10,"l":10,"win_pct":50,"pj":0,"source":"Error"}

def calcular_nba(s1,s2,aj_local,aj_visita):
    HOME_ADV=2.5
    pts1=(s1["ppg_home"]+s2["opp"])/2 + HOME_ADV/2 + aj_local
    pts2=(s2["ppg_away"]+s1["opp"])/2 - HOME_ADV/2 + aj_visita
    total=pts1+pts2; diff=pts1-pts2
    forma=(s1["win_pct"]-s2["win_pct"])*0.08
    diff_aj=diff+forma
    return {"pts1":pts1,"pts2":pts2,"total":total,"diff":diff,"diff_ajustado":diff_aj,"pace":(s1["pace"]+s2["pace"])/2,"local_ml":prob_gana(diff_aj),"visita_ml":100-prob_gana(diff_aj),"forma":forma}

# --- UI ---
st.title("🏀 NBA V2.1 - Lesiones Auto + Cuotas Reales")

# Cargar lesiones y cuotas al inicio
lesiones_all=get_lesiones_nba()
cuotas_all, msg_cuotas=get_cuotas_reales()
st.sidebar.info(msg_cuotas)
if lesiones_all:
    st.sidebar.warning(f"🚑 {sum(len(v) for v in lesiones_all.values())} lesionados detectados")

c1,c2=st.columns(2)
with c1:
    q1=st.text_input("Equipo Local",placeholder="cavs, lakers",key="nba1")
    t1=st.selectbox("Local",buscar_nba(q1),format_func=lambda x: f"{x['name']} ({x['short']})",key="s1") if q1 else None
with c2:
    q2=st.text_input("Equipo Visita",placeholder="okc, warriors",key="nba2")
    t2=st.selectbox("Visita",buscar_nba(q2),format_func=lambda x: f"{x['name']} ({x['short']})",key="s2") if q2 else None

# Mostrar lesiones de los equipos elegidos
aj_les_local_auto=0; aj_les_visita_auto=0
if t1 and t2:
    st.subheader("🚑 Lesiones Automáticas (ESPN)")
    col_les1, col_les2 = st.columns(2)
    with col_les1:
        les1=lesiones_all.get(t1['name'],[])
        if les1:
            for L in les1: st.write(f"**{t1['short']}** {L['jugador']} - {L['status']} - Impacto -{L['impacto_pts']} pts")
            aj_les_local_auto=-sum(L['impacto_pts'] for L in les1)
            st.error(f"Impacto total Local: {aj_les_local_auto} pts")
        else: st.success(f"{t1['name']}: Sin lesionados importantes")
    with col_les2:
        les2=lesiones_all.get(t2['name'],[])
        if les2:
            for L in les2: st.write(f"**{t2['short']}** {L['jugador']} - {L['status']} - Impacto -{L['impacto_pts']} pts")
            aj_les_visita_auto=-sum(L['impacto_pts'] for L in les2)
            st.error(f"Impacto total Visita: {aj_les_visita_auto} pts")
        else: st.success(f"{t2['name']}: Sin lesionados importantes")
    st.caption("Puedes ajustar manualmente abajo si ESPN se equivoca. El ajuste auto ya está aplicado.")

st.subheader("⚙️ Ajustes Manuales Extra")
a1,a2,a3,a4=st.columns(4)
with a1: b2b_local=st.checkbox("Local Back-to-Back (-2.5)"); extra_local=st.number_input("Ajuste manual Local",value=0.0,step=0.5)
with a2: b2b_visita=st.checkbox("Visita Back-to-Back (-2.5)"); extra_visita=st.number_input("Ajuste manual Visita",value=0.0,step=0.5)
with a3: descanso_local=st.number_input("Descanso extra Local",value=0.0,step=0.5)
with a4: descanso_visita=st.number_input("Descanso extra Visita",value=0.0,step=0.5)

# Buscar cuota real para este partido
cuota_real_encontrada=None
if t1 and t2:
    for k,v in cuotas_all.items():
        if t1['name'] in k and t2['name'] in k:
            cuota_real_encontrada=v; break

st.subheader("💰 Cuotas - Reales si hay API, manual si no")
if cuota_real_encontrada:
    st.success(f"✅ Cuotas reales encontradas en {cuota_real_encontrada.get('casa_h2h','')} / {cuota_real_encontrada.get('casa_total','')} - Línea Total {cuota_real_encontrada.get('total_line')} - Spread {cuota_real_encontrada.get('spread_line')}")
    def_cuota_over=cuota_real_encontrada.get('total_over',1.90) or 1.90
    def_cuota_local=cuota_real_encontrada.get('h2h_home',1.90) or 1.90
    def_cuota_visita=cuota_real_encontrada.get('h2h_away',1.90) or 1.90
    def_cuota_ats=cuota_real_encontrada.get('spread_home',1.90) or 1.90
    def_linea=cuota_real_encontrada.get('total_line',220.5)
    def_spread=cuota_real_encontrada.get('spread_line',-5.5)
else:
    st.info("Usando cuotas manuales. Pon tu ODDS_API_KEY en Secrets para cuotas reales.")
    def_cuota_over=1.90; def_cuota_local=1.90; def_cuota_visita=1.90; def_cuota_ats=1.90; def_linea=220.5; def_spread=-5.5

o1,o2,o3,o4=st.columns(4)
with o1: cuota_over=st.number_input("Cuota Over",value=float(def_cuota_over),step=0.01)
with o2: cuota_local_ml=st.number_input("Cuota Local ML",value=float(def_cuota_local),step=0.01)
with o3: cuota_visita_ml=st.number_input("Cuota Visita ML",value=float(def_cuota_visita),step=0.01)
with o4: cuota_ats_local=st.number_input("Cuota Handicap Local",value=float(def_cuota_ats),step=0.01)
linea_total=st.number_input("Línea Total",value=float(def_linea),step=0.5)
spread_local=st.number_input("Spread Local",value=float(def_spread),step=0.5)

if t1 and t2:
    if st.button("🔥 ANALIZAR NBA V2.1",type="primary",use_container_width=True):
        with st.spinner(f"Analizando {t1['name']} vs {t2['name']}..."):
            s1=get_nba_stats(t1); s2=get_nba_stats(t2)
            aj_local=aj_les_local_auto+extra_local+descanso_local+(-2.5 if b2b_local else 0)
            aj_visita=aj_les_visita_auto+extra_visita+descanso_visita+(-2.5 if b2b_visita else 0)
            comp=calcular_nba(s1,s2,aj_local,aj_visita)
            st.session_state['nba']={'t1':t1,'t2':t2,'s1':s1,'s2':s2,'comp':comp,
                'cuotas':{'over':cuota_over,'local':cuota_local_ml,'visita':cuota_visita_ml,'ats':cuota_ats_local},
                'linea':linea_total,'spread':spread_local,'aj_local':aj_local,'aj_visita':aj_visita}
        st.rerun()

if st.session_state.get('nba'):
    a=st.session_state['nba']; t1=a['t1']; t2=a['t2']; s1=a['s1']; s2=a['s2']; comp=a['comp']; cuotas=a['cuotas']; linea=a['linea']; spread=a['spread']
    st.subheader(f"✅ {t1['name']} vs {t2['name']}")
    st.info(f"ℹ️ {t1['name']}: {s1['source']} | Ajuste {a['aj_local']:+.1f} pts | {t2['name']}: {s2['source']} | Ajuste {a['aj_visita']:+.1f} pts")
    p_over=prob_over(comp['total'],linea); p_under=100-p_over
    p_local_cubre=prob_cubre(comp['diff_ajustado'],abs(spread)); p_visita_cubre=100-p_local_cubre
    m1,m2,m3,m4,m5=st.columns(5)
    m1.metric("Total Esp",f"{comp['total']:.1f}",f"Over {linea} {p_over}%")
    m2.metric("Pace",f"{comp['pace']:.1f}",f"{'Rápido' if comp['pace']>228 else 'Lento'}")
    m3.metric(f"ML {t1['short']}",f"{comp['local_ml']}%",f"{comp['pts1']:.1f} pts")
    m4.metric("Handicap",f"{comp['diff']:+.1f}",f"ATS {spread}: {p_local_cubre}%")
    m5.metric(f"ML {t2['short']}",f"{comp['visita_ml']}%",f"{comp['pts2']:.1f} pts")
    st.divider()
    st.subheader("🏆 Ranking por EV REAL")
    raw=[
        {"Apuesta":f"Over {linea} ({comp['total']:.1f})","Prob":p_over,"Cuota":cuotas['over'],"Tipo":"Over"},
        {"Apuesta":f"Under {linea} ({comp['total']:.1f})","Prob":p_under,"Cuota":cuotas['over'],"Tipo":"Under"},
        {"Apuesta":f"LOCAL ML {t1['short']} ({comp['local_ml']}%)","Prob":comp['local_ml'],"Cuota":cuotas['local'],"Tipo":"ML Local"},
        {"Apuesta":f"VISITA ML {t2['short']} ({comp['visita_ml']}%)","Prob":comp['visita_ml'],"Cuota":cuotas['visita'],"Tipo":"ML Visita"},
        {"Apuesta":f"Handicap {t1['short']} {spread} ({p_local_cubre}%)","Prob":p_local_cubre,"Cuota":cuotas['ats'],"Tipo":"ATS Local"},
        {"Apuesta":f"Handicap {t2['short']} +{abs(spread)} ({p_visita_cubre}%)","Prob":p_visita_cubre,"Cuota":cuotas['ats'],"Tipo":"ATS Visita"},
    ]
    bets=[]
    for b in raw:
        ev,kelly=valor_y_kelly(b["Prob"],b["Cuota"])
        bets.append({**b,"EV %":ev,"Kelly %":kelly,"Veredicto":"✅ VALOR" if ev>0 else "❌ SIN VALOR"})
    df_bets=pd.DataFrame(bets).sort_values("EV %",ascending=False)
    df_bets["Rank"]=["🥇 MEJOR" if i==0 and row["EV %"]>0 else "" for i,(_,row) in enumerate(df_bets.iterrows())]
    st.dataframe(df_bets[["Rank","Apuesta","Prob","Cuota","EV %","Kelly %","Veredicto","Tipo"]],use_container_width=True)
    mejor=df_bets.iloc[0]
    if mejor["EV %"]>0:
        st.success(f"🎯 MEJOR POR VALOR: {mejor['Apuesta']} | Prob {mejor['Prob']}% | Cuota {mejor['Cuota']} | EV +{mejor['EV %']}% | Kelly 1/4 = {mejor['Kelly %']/4:.1f}% de banca")
    else:
        st.warning(f"⚠️ NO HAY VALOR. Mejor opción {mejor['Apuesta']} con EV {mejor['EV %']}%. NO APOSTAR.")
    # Backtest
    st.divider(); st.subheader("📊 Backtest")
    c_r1,c_r2,c_r3=st.columns(3)
    with c_r1: res_local=st.number_input("Puntos reales Local",value=0,step=1)
    with c_r2: res_visita=st.number_input("Puntos reales Visita",value=0,step=1)
    with c_r3:
        if st.button("💾 Guardar Resultado"):
            total_real=res_local+res_visita
            fila={"fecha":datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),"partido":f"{t1['name']} vs {t2['name']}","total_pred":round(comp['total'],1),"total_real":total_real,"error_total":round(abs(comp['total']-total_real),1),"prob_over":p_over,"acierto_over":1 if total_real>linea else 0,"prob_ml_fav":max(comp['local_ml'],comp['visita_ml']),"acierto_ml":1 if (res_local>res_visita and comp['local_ml']>50) or (res_visita>res_local and comp['visita_ml']>50) else 0,"mejor_ev":mejor["EV %"],"lesion_aj_local":a['aj_local'],"lesion_aj_visita":a['aj_visita']}
            archivo="backtest_nba.csv"; df_hist=pd.DataFrame([fila])
            if os.path.exists(archivo): df_hist.to_csv(archivo,mode='a',header=False,index=False)
            else: df_hist.to_csv(archivo,index=False)
            st.success("Guardado")
    if os.path.exists("backtest_nba.csv"):
        hist=pd.read_csv("backtest_nba.csv")
        ca,cb,cc=st.columns(3)
        ca.metric("Partidos",len(hist)); cb.metric("Acierto Over",f"{hist['acierto_over'].mean()*100:.1f}%"); cc.metric("Error medio",f"{hist['error_total'].mean():.1f} pts")
        st.dataframe(hist.tail(10),use_container_width=True)
