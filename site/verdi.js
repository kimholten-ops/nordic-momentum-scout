"use strict";

// Første overslag fra eksisterende dashboarddata. Ingen regnskapstak eller varsel i denne visningen.
function verdiOverslag(u) {
  const ok = n => Number.isFinite(n) && n > 0;
  const rader = (u.kandidater || []).map(k => {
    const r = {navn:k.navn, yahoo:k.yahoo, kurs:k.kurs, kursdato:k.kursdato, valuta:k.valuta,
      sektor:k.sektor, grunner:[...(k.utelatt || [])], status:"Utelatt", poeng:0};
    const a = k.aar || [];
    if (a.length !== 5 || !a.every(ok) || ![k.kurs,k.yield,k.rel].every(ok)) {
      r.grunner.push("Ufullstendig utbytte- eller kurshistorikk");
      return r;
    }
    const vekst = (a[0] / a[4]) ** .25 - 1;
    const [profil, krav, rabatt] = vekst + 1e-12 >= .07 ? ["Utbyttevekst",.03,.10]
      : vekst + 1e-12 >= .04 ? ["Stabil",.05,.15] : ["Høyutbytte",.08,.25];
    const grunnlag = Math.min(a[0], a.slice(0,3).sort((x,y) => x-y)[1]);
    const normal = k.yield / k.rel;
    const tak = {"Historisk pris":grunnlag / normal * (1-rabatt), "Avkastningskrav":grunnlag / krav};
    const maks = Math.min(...Object.values(tak));
    if (a[0] < .8 * a[1] || vekst < -1e-12) r.grunner.push("Fallende utbytte eller stort kutt");
    if (k.kursdato !== u.oppdatert?.slice(0,10)) r.grunner.push("Kurs fra en annen dato");
    if (!r.grunner.length) r.status = k.kurs <= maks ? "Innenfor" : "Følg";
    return {...r, profil, krav, rabatt, normal, grunnlag, tak, maks, vekst, direkte:grunnlag/k.kurs,
      poeng:maks/k.kurs*(1+Math.max(0,Math.min(.15,vekst)))};
  });
  return {oppdatert:u.oppdatert, rader, enkel:true};
}

function verdiFane(privat, u) {
  const s = document.getElementById("verdi");
  const v = privat || verdiOverslag(u || {});
  const rader = v.rader;
  const datoV = dato(v.oppdatert);
  const iDag = new Intl.DateTimeFormat("sv-SE",{timeZone:"Europe/Oslo"}).format(new Date());
  const pct = n => n == null ? "–" : fmt(n * 100, 1) + " %";
  const p = text => el("p", {text});
  const under = text => el("p", {class:"under",text});
  const valg = (navn, liste) => el("select", {"aria-label":navn},
    ...liste.map(([value, text]) => el("option",{value,text})));
  s.replaceChildren(el("h2", {text:"Verdi · nordiske utbytteaksjer"}),
    under(datoV + " · " + (v.enkel ? "Foreløpig prisoverslag fra Utbytte" : "Lokal kvalitetskontroll · Telegram " + (v.telegram ? "aktivert" : "av"))));
  if (datoV !== iDag) s.append(el("p",{class:"neg",text:"Historisk øyeblikksbilde. Kontroller ny kurs og siste melding før du vurderer en aksje."}));
  if (v.enkel) s.append(p("Overslaget bruker historiske utbytter og kurser. Last inn lokal analyse for årsanslag, regnskapstak, nye prisvarsler og historisk test."));
  if (u !== undefined) {
    const fil = el("input", {type:"file",accept:".json", "aria-label":"Lokal verdi.json"});
    const feil = el("span",{role:"alert"});
    fil.onchange = async () => {
      if (!fil.files.length) return;
      try {
        const data = JSON.parse(await fil.files[0].text());
        if (!Array.isArray(data.rader) || !data.rader.every(r => r.yahoo && Array.isArray(r.grunner)) ||
            !data.oppdatert || !data.test) throw Error();
        verdiFane(data, u);
      } catch { feil.textContent = "Velg verdi.json fra lokal analyse."; }
    };
    const bytt = el("button",{type:"button",text:"Tilbake til overslag"});
    bytt.onclick = () => verdiFane(null, u);
    s.append(el("details",{class:"forklaring"},el("summary",{text:"Åpne lokal analyse"}),
      p("Kjør python -m src.verdi i Scout. Velg data/verdi/verdi.json. Filen leses bare i nettleseren."),
      fil, feil, privat ? bytt : null));
  }
  const status = valg("Visning",[["Aktuelle","Innenfor og følg"],["Innenfor","Innenfor grensen"],["Følg","Følg"],
    ["Utelatt","Utelatt"],["Alle","Alle aksjer"]]);
  const sok = el("input",{type:"search",placeholder:"Selskap, ticker eller sektor","aria-label":"Søk"});
  const profil = valg("Utbytteprofil",["Alle profiler","Utbyttevekst","Stabil","Høyutbytte"].map(x => [x,x]));
  const kutt = valg("Utbyttescenario",[[0,"Uendret utbytte"],[.1,"10 % kutt"],[.2,"20 % kutt"],[.3,"30 % kutt"]]);
  const liste = el("div",{class:"u-liste"});
  const oversikt = el("div",{class:"kpier"});
  const funn = el("p",{class:"under",role:"status"});
  s.append(el("div",{class:"u-filter"},sok,status,profil,kutt),oversikt,
    el("h3",{text:"Prioritert handleliste"}),funn,liste);
  function kort(r) {
    const pris = n => n == null ? "–" : kr(n) + " " + (r.valuta || "");
    const felt = (navn, tekst, farge="") => el("span",{class:farge},el("small",{text:navn}),tekst);
    const gyldig = r.status !== "Utelatt";
    const info = el("div",{class:"v-info"}, p([r.sektor, r.profil, "Kursdato " + dato(r.kursdato)].filter(Boolean).join(" · ")));
    if (r.grunner.length) info.append(p(r.grunner.join(" · ")));
    if (r.tak) {
      info.append(p("Prisgrenser · " + Object.entries(r.tak).map(([navn,n]) => navn + " " + pris(n)).join(" · ")),
        under("Årsbeløp " + pris(r.grunnlag) + " · vekst per år " + pst(r.vekst) + " · historisk direkteavkastning " +
          pct(r.normal) + " · rabatt " + pct(r.rabatt) + " · avkastningskrav " + pct(r.krav)));
      if (!gyldig) info.append(under("Delberegning. Aksjen er utelatt selv om ett eller flere pristak er kjent."));
      if (!v.enkel) info.append(under("Regnskap hentet " + dato(r.hentet) + " · indikert utbytte " + pris(r.anslag) +
        " · utbetalingsgrad " + pct(r.payout) + " · egenkapitalavkastning " + pct(r.roe) +
        (r.pb != null ? " · P/B " + fmt(r.pb,2) : " · P/E " + fmt(r.pe,2) + " · kontantstrømdekning " + fmt(r.fcf,2))));
    }
    return el("details",{class:"v-aksje"},el("summary",{},
      el("strong",{},(r.ny && !Number(kutt.value) ? "Ny · " : "") + (r.navn || r.yahoo),
        el("small",{text:r.yahoo + " · " + r.status + " · Vis grunnlag"})),
      felt("Kurs",pris(r.kurs)),felt("Prisgrense",gyldig ? pris(r.maks) : "–",r.status === "Innenfor" ? "pos" : ""),
      felt(gyldig && r.kurs > r.maks ? "Nødvendig fall" : "Direkteavk.",gyldig ?
        (r.kurs > r.maks ? pct(1-r.maks/r.kurs) : pct(r.direkte)) : "–")), info);
  }
  function tegn() {
    const faktor = 1 - Number(kutt.value);
    const alle = rader.map(r => {
      if (faktor === 1 || !r.tak || r.status === "Utelatt") return r;
      const tak = {...r.tak};
      tak["Historisk pris"] *= faktor;
      tak["Avkastningskrav"] *= faktor;
      const maks = Math.min(...Object.values(tak));
      return {...r,tak,maks,poeng:r.poeng*maks/r.maks,direkte:r.direkte*faktor,grunnlag:r.grunnlag*faktor,
        status:r.kurs <= maks ? "Innenfor" : "Følg"};
    });
    const ant = x => alle.filter(r => r.status === x).length;
    oversikt.replaceChildren(kpi(fmt(alle.length),"vurdert"),kpi(fmt(ant("Innenfor")),"innenfor prisgrensen"),
      kpi(fmt(ant("Følg")),"over prisgrensen"),kpi(fmt(ant("Utelatt")),"utelatt"));
    const rekkefolge = ["Innenfor","Følg","Utelatt"];
    const treff = alle.filter(r => (status.value === "Alle" || (status.value === "Aktuelle" ?
      r.status !== "Utelatt" : r.status === status.value)) && (profil.selectedIndex === 0 || profil.value === r.profil) &&
      [r.navn,r.yahoo,r.sektor].join(" ").toLowerCase().includes(sok.value.trim().toLowerCase()))
      .sort((a,b) => rekkefolge.indexOf(a.status)-rekkefolge.indexOf(b.status) || b.poeng-a.poeng);
    funn.textContent = (treff.length ? fmt(treff.length) + " treff" : "Ingen treff. Velg Alle aksjer for å se årsakene.") +
      (faktor === 1 ? " · Simulering uten ordre" : " · Kun utbytteprisene stresses. Øvrige krav og utelatte aksjer står fast.");
    liste.replaceChildren();
    let start = 0;
    function flere() {
      liste.append(...treff.slice(start,start+25).map(kort));
      start += 25;
      if (start < treff.length) {
        const b = el("button",{type:"button",text:"Vis flere"});
        b.onclick = () => { b.remove(); flere(); };
        liste.append(b);
      }
    }
    flere();
  }
  for (const e of [status,sok,profil,kutt]) e.addEventListener("input",tegn);
  tegn();
  s.append(el("details",{class:"forklaring"},el("summary",{text:"Hvordan settes grensen?"}),
    p("Laveste pristak gjelder. Utbyttet er det laveste av siste periode og treårsmedianen, også begrenset av årsanslaget i lokal analyse. Ekstrautbytter kan forekomme. Kontroller selskapets vedtak."),
    p("Årlig vekst fra eldste til nyeste av fem årsbeløp bestemmer profilen. Fra 7 % vekst kreves 3 % direkteavkastning og 10 % rabatt mot historisk prising. Fra 4 % kreves 5 % og 15 %. Ved lavere vekst kreves 8 % og 25 %."),
    p("Lokal analyse krever i tillegg dekning og setter P/E-tak på 18, 15 eller 12. Finans får P/B-tak 1,5. Grensene er antakelser. Listen vektlegger prisgrense delt på kurs, ganget med 1 pluss årlig vekst begrenset til 15 %.")));
  if (v.test) {
    const t = v.test;
    s.append(el("h3",{text:"Historisk sammenligning"}));
    if (t.feil) s.append(p(t.feil));
    else s.append(under(t.fra + " – " + t.til + " · " + fmt(t.belop) + " kr per måned · " + fmt(t.innskutt) + " kr innskutt"),
      tabell([{navn:"Modell",vis:r=>r.navn},{navn:"Sluttverdi",t:1,vis:r=>fmt(r.slutt)+" kr"},
        {navn:"Årlig IRR",t:1,vis:r=>pst(r.aar,2)},{navn:"Mnd. uten kjøp",t:1,vis:r=>fmt(r.vent)}],t.rader),
      under("Prisregler mot grunnmodellen, uten dagens regnskapstall eller årsanslag. Historisk utvalg kan favorisere overlevende selskaper. Scenariet over endrer ikke testen."));
  }
}
