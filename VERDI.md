# Verdi i Nordic Momentum Scout

Verdi er beslutningsstøtte for langsiktig sparing. Den overstyrer ingen av kjøpene i Utbytte, og ingen kode her sender ordre til megler.

## To visninger

* Fanen **Verdi** beregner et første overslag i nettleseren hver gang Scout åpnes med nye utbyttedata. Ingen endring i Pages-eksporten er nødvendig. Overslaget bruker historiske pris- og utbytteregler og filtrene som allerede ligger i Utbytte.
* Den lokale analysen leser en separat kopi av Scout. Den legger til årsanslag, krav til dekning, P/E eller P/B, hendelser ved passering av grensen og tilbaketest. Resultatene ligger i den ignorerte mappen `data/verdi/`. Ikke legg disse filene i site/ eller Git.

Med Python 3.12 og prosjektets avhengigheter installert, kjør fra prosjektroten.

```sh
python -m src.verdi
```

Åpne `data/verdi/Verdi.html` direkte fra disken, eller velg **Åpne lokal analyse** i fanen og les inn `data/verdi/verdi.json`. En import gjelder bare den åpne siden. Oppdater den lokale HTML-filen i nettleseren etter ny kjøring.

* `python -m src.verdi --daglig` starter en lokal prosess med en gang og sjekker igjen på hverdager fra kl. 21 norsk tid. La prosessen stå på. Den installerer ingen tjeneste.
* `python -m src.verdi --db sti/til/momentum.db` leser en eksisterende kopi skrivebeskyttet.
* `python -m src.verdi_test sti/til/momentum.db` kjører bare historisk sammenligning.
* Prisvarsler er synlige som «Ny» ved overgang fra Følg til Innenfor. Første gyldige observasjon setter utgangspunktet. Manglende data nullstiller ikke nivået. En overgang kan også skyldes nye utbytte- eller regnskapstall. Telegram er av som standard. For lokal varsling kreves `VERDI_VARSLE=1`, `TELEGRAM_TOKEN` og `TELEGRAM_CHAT_ID` i det lokale miljøet. Unngå delte mottakere.

## Prisregel

Universet følger Scouts aktive ASK-filter med kurser siste 14 dager. Den lokale analysen markerer selskaper uten månedsdata som utelatt. Andre sperrer i Utbytte gjelder fortsatt, inkludert porteføljegrensene i grunnlaget. Bare selskaper med kurs fra vurderingsdagen kan få nytt varsel. Manglende data betyr at aksjen ikke er ferdig vurdert.

Fem tolvmånedersbeløp gir fire vekstintervaller. Siste utbytte og medianen av de tre siste årene begrenser årsgrunnlaget. I full vurdering begrenses det også av indikert årsutbytte i handelsvaluta. Kontroller ordinært utbytte, kapitalutdelinger, splitt og engangseffekter mot selskapets rapporter. Tallene er brutto.

| Årlig utbyttevekst | Profil | Minste direkteavkastning | Rabatt | P/E-tak |
|---|---|---:|---:|---:|
| Minst 7 % | Utbyttevekst | 3 % | 10 % | 18 |
| Fra 4 til under 7 % | Stabil | 5 % | 15 % | 15 |
| Fra 0 til under 4 % | Høyutbytte | 8 % | 25 % | 12 |

Laveste pristak gjelder.

1. Årsgrunnlag delt på historisk median av normal direkteavkastning, redusert med rabatten. Minst 36 observasjoner av 60 mulige.
2. Årsgrunnlag delt på avkastningskravet.
3. Lokalt brukes i tillegg siste tolv måneders resultat per aksje ganger P/E-taket. For finans brukes bokført egenkapital per aksje ganger 1,5 i stedet. Etter første installasjon kan bokverdi mangle frem til neste ukentlige henting.

Grensene er skjønnsmessige antakelser. Prisgrense delt på kurs, multiplisert med én pluss årlig utbyttevekst begrenset til 15 %, rangerer aksjene innen hver gruppe. Stresstesten senker de to første takene samtidig. Den modellerer ikke samtidige fall i resultat, kontantstrøm eller egenkapital.

Lokale sperrer omfatter blant annet fallende utbytte, årsanslag som tyder på kutt over 20 %, negativt eller utilstrekkelig resultat, svak utbyttedekning og regnskapstall hentet for over sju dager siden. Selskapets handels- og rapporteringsvaluta må stemme. Tidspunktet gjelder når data ble hentet, ikke når rapporten ble utgitt. Kontantstrømkravet gjelder utenom finans. Porteføljefilteret bygger på eksisterende Scout-data og kjenner ingen endringer i kontoen etter siste registrering.

## Historisk kontroll

[Kontrollkjøring på en skrivebeskyttet kopi](https://github.com/kimholten-ops/nordic-momentum-scout/actions/runs/53152368185) for april 2013 til desember 2026. Månedlig innskudd var 3 000 kr og samlet innskudd 495 000 kr.

| Modell | Sluttverdi i NOK | Årlig pengevektet avkastning | Måneder uten kjøp |
|---|---:|---:|---:|
| Verdi, prisregler | 1 288 079 | 12,95 % | 18 |
| Utbytte, grunnmodell | 1 346 325 | 13,52 % | 0 |
| OSEBX med modellert fondskostnad | 1 228 412 | 12,34 % | – |
| URTH, MSCI World i NOK | 1 433 569 | 14,32 % | – |

Begge aksjestrategier bruker samme sparebeløp, utbyttehistorikk og eksisterende simulator med valutakurser, kurtasje, glidning, kildeskatt og porteføljegrenser. Valg og simulert kjøp bygger på forrige månedsslutt. Kontanter kan bli stående uinvestert. Referansene bruker indeks- og fondskurser med modellens egne kostnadsforutsetninger.

Utvalget kan være skjevt mot selskaper som fortsatt finnes. Vi mangler komplette historiske ASK- og sektorklassifiseringer, regnskapsversjoner og årsanslag. Testen sammenligner prisreglene med Utbyttes historiske grunnmodell. Begge avviker fra reglene som vurderes med ferske data. Den lokale loggen bevarer dagens første gyldige liste for senere etterprøving. Historiske utfall gir ingen sikker prognose.

## Daglig kjøring i GitHub Actions

Arbeidsflyten «Verdi – daglig vurdering» kjører etter at «Kurser og rapport» har fullført på standardgrenen. Den kan også startes manuelt. Den leser en separat databasekopi, kjører analysen i minnet og bruker Scouts eksisterende Telegram-chat ved nye passeringer. Ingen ny publisering av individuelle vurderinger. Overslaget i nettleseren og den valgfrie lokale analysen fungerer som før. La lokal Telegram-varsling stå av for å unngå dobbeltvarsling.

For å gjenkjenne passeringer beholder jobben kun ticker, innenfor/utenfor og datoer i en kryptert GitHub Actions-cache. Nøkkelen avledes med HKDF fra botens token med egen kontekst for denne funksjonen og chatten. Ved bytte av token eller chat, eller slettet cache, starter den på nytt uten å varsle på første observasjon. Ved leveringsfeil kan den kjøres på nytt samme dag. Verdi har ingen skrivetilgang til porteføljen eller Scout-databasen.
