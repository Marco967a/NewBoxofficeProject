# NewBoxofficeProject

Pipeline Python per raccogliere i dati settimanali del box office italiano da
[ComingSoon.it](https://www.comingsoon.it/cinema/boxoffice/), arricchire i film
tramite TMDB e salvare i dati in PostgreSQL.

## Indice

- [Funzionalità](#funzionalità)
- [Architettura](#architettura)
- [Prerequisiti](#prerequisiti)
- [Configurazione](#configurazione)
- [Sicurezza e credenziali](#sicurezza-e-credenziali)
- [Installazione](#installazione)
- [Esecuzione](#esecuzione)
- [Test e Continuous Integration](#test-e-continuous-integration)
- [Schema dati](#schema-dati)
- [Ciclo di vita e retention dei dati](#ciclo-di-vita-e-retention-dei-dati)
- [Cronologia del progetto](#cronologia-del-progetto)
- [Limitazioni e prossimi passi](#limitazioni-e-prossimi-passi)

## Funzionalità

- Parsing della classifica settimanale di ComingSoon.
- Estrazione di intervallo date, posizione, titolo, distributore, incasso,
  schermi e settimane di programmazione.
- Normalizzazione in oggetti `WeeklyBoxOfficeRecord`.
- Collegamento di ogni film della classifica al film TMDB (`movie_id`) con punteggio di somiglianza, revisione dei casi incerti e override manuali.
- Bootstrap opzionale dei film TMDB più redditizi.
- Upsert idempotente delle tabelle `movies` e `weekly_box_office`, con schema gestito da migrazioni SQL versionate.
- Tracciamento delle esecuzioni nella tabella `ingestion_runs`.
- Modalità `--dry-run` per analizzare i dati senza scrivere nel database.

## Architettura

```text
app/
├── models/          Modelli dati
├── parsers/         Parser ComingSoon e normalizzazione
├── repositories/    Accesso e upsert PostgreSQL
├── services/        Orchestrazione bootstrap e caricamento weekly
├── db.py            Connessioni PostgreSQL per ruolo (app, owner, ro)
├── credentials.py   Accesso ai segreti (variabili d'ambiente o Gestione credenziali)
├── roles.py         Ruoli PostgreSQL a privilegi minimi, grant e verifica
├── migrations.py    Runner delle migrazioni SQL
├── health.py        Controlli di salute e qualità sul database
├── notifications.py Messaggio e invio webhook per i guasti della pipeline
├── http_retry.py    GET con retry/backoff su errori transitori (TMDB, Wayback)
├── matching.py      Punteggio e decisione dei match (logica pura)
├── validation.py    Controlli di qualità sui record weekly
├── settings.py      Configurazione (.env per i valori non segreti)
└── tmdb_client.py   Client API TMDB
scripts/
├── bootstrap.py     Carica i film da TMDB
├── weekly_run.py    Carica la classifica weekly da ComingSoon
├── resolve_matches.py  Collega i film della classifica ai film TMDB (movie_id)
├── migrate.py       Applica le migrazioni (ruolo owner) e riapplica i privilegi (--status per lo stato)
├── recover_from_wayback.py  Recupera da Wayback le settimane mancanti
├── health_check.py  Controlli di salute e qualità (esce con 1 se c'è un FAIL)
├── notify.py        Notifica desktop/webhook sui guasti (chiamato da run_weekly.ps1)
├── manage_secrets.py  Gestione dei segreti nel deposito credenziali
├── setup_db_roles.py  Crea i ruoli a privilegi minimi e ne verifica i permessi
├── backup_db.py     Backup con pg_dump in backups/
├── harden_permissions.ps1  Limita i permessi di .env, backups e logs al solo utente
├── run_weekly.ps1   Esecuzione non presidiata: pipeline + health check + pubblicazione sul sito, con log
├── register_weekly_task.ps1  Registra/rimuove l'attività pianificata di Windows
├── export_site_data.py  Esporta i KPI per il sito vetrina (boxoffice-site), niente se l'health check è in FAIL
├── mark_gap.py      Registra (o toglie) una settimana mancante non recuperabile (tabella known_gaps)
├── film_report.py   Report PDF per un singolo film (grafici, scheda TMDb, confronto con altri film)
└── verify_db.py     Verifica i dati nel database
migrations/          Migrazioni SQL numerate (001_baseline.sql, ...)
init_db.py           Alias di scripts/migrate.py
main_v3.py           Esegue caricamento weekly e risoluzione dei match in sequenza
tests/               Test di regressione
```

Il flusso completo eseguito da `main_v3.py` è:

1. recupero e parsing della classifica ComingSoon;
2. upsert dei record nella tabella `weekly_box_office` e registrazione dell'esito in `ingestion_runs`;
3. risoluzione dei match: i film ancora senza `movie_id` vengono cercati su TMDB e, se il match è netto,
   scaricati nella tabella `movies`.

Il bootstrap dei film più redditizi (`scripts/bootstrap.py`) non fa più parte della pipeline: `movies`
si popola solo con i film che compaiono davvero nelle classifiche italiane.

## Prerequisiti

- Python 3.14 consigliato (la CI usa Python 3.14, per restare allineata all'ambiente locale).
- PostgreSQL raggiungibile dall'ambiente di esecuzione.
- Una chiave API TMDB per il bootstrap dei film.

## Configurazione

Copiare `.env.example` in `.env` nella root del progetto (il file è escluso dal controllo versione). **Contiene solo
valori non segreti**: host, nome del database e i nomi dei ruoli PostgreSQL. Password e chiavi API stanno nella
Gestione credenziali di Windows (vedi «Sicurezza e credenziali»); in CI si passano come variabili d'ambiente.

```dotenv
DB_HOST=localhost
DB_NAME=boxoffice
DB_USER=boxoffice_app
DB_OWNER_USER=boxoffice_owner
DB_RO_USER=boxoffice_ro
```

Sono obbligatorie `DB_HOST`, `DB_NAME` e `DB_USER`. `DB_PORT`, `LOG_LEVEL` e `REQUEST_TIMEOUT` hanno valori
predefiniti.

## Sicurezza e credenziali

**Ruoli PostgreSQL a privilegi minimi.** Nessuno è superutente (un superutente può eseguire comandi sul sistema con
`COPY ... PROGRAM` e leggere file del server: una sua password trapelata equivale a compromettere l'utente Windows).

| Ruolo | Chi lo usa | Cosa può fare |
|---|---|---|
| `boxoffice_owner` | solo `scripts/migrate.py` e `backup_db.py` | proprietario del database e degli oggetti; unico con DDL — se non è configurato nel deposito si ripiega su `app` (innocuo quando `app` ha comunque privilegi sufficienti, come un unico superutente in CI); se il DDL viene davvero rifiutato per permessi, `app/migrations.py` traduce l'errore in un messaggio chiaro invece di un errore Postgres criptico |
| `boxoffice_app` | pipeline, resolver, recupero da Wayback | `SELECT`/`INSERT`/`UPDATE` (e `DELETE` solo su `source_movies` e `match_candidates`); nessun DDL, nessun `TRUNCATE` |
| `boxoffice_ro` | `health_check.py`, `verify_db.py`, analisi | solo `SELECT` |
| `boxoffice_test` | test di integrazione locali | può creare database temporanei; nessun accesso al database reale |

I privilegi sono dichiarati tabella per tabella in `TABLE_PRIVILEGES` (`app/roles.py`): una tabella nuova non è
accessibile a nessuno finché non viene aggiunta lì (un test lo impone), e `migrate.py` riapplica i privilegi dopo
ogni migrazione. Le password sono passate a PostgreSQL già trasformate in hash SCRAM, quindi non compaiono nemmeno
nei log del server.

**Dove stanno i segreti.** Nella Gestione credenziali di Windows (cifrata con DPAPI e legata al mio account), servizio
`NewBoxofficeProject`: `db:<ruolo>`, `tmdb_api_key`, `tmdb_read_token`. Se una variabile d'ambiente con lo stesso
scopo è impostata (`DB_PASSWORD`, `TMDB_API_KEY`, `TMDB_READ_TOKEN`) ha la precedenza: serve alla CI. Quindi `.env`, i
backup, i log e la cartella del progetto non contengono segreti.

Un guasto nella scrittura o cancellazione (deposito non raggiungibile o bloccato) esce con un messaggio leggibile,
non con il traceback grezzo di `keyring`.

```powershell
python scripts/manage_secrets.py list                    # cosa c'è nel deposito (mai i valori)
python scripts/manage_secrets.py set tmdb_read_token     # chiede il valore senza mostrarlo
python scripts/manage_secrets.py get db:postgres --show  # recupero della password amministratore, se serve
python scripts/setup_db_roles.py --verify-only           # prova cosa possono e cosa NON possono fare i ruoli
python scripts/setup_db_roles.py --rotate                # nuove password per tutti i ruoli
python scripts/backup_db.py --label prima_di_x           # backup con pg_dump in backups/ (poi applica la retention, vedi «Ciclo di vita e retention dei dati»)
```

**Prima configurazione** (una tantum, da amministratore PostgreSQL): `python scripts/manage_secrets.py import-env --strip`
sposta nel deposito i segreti eventualmente presenti in `.env`; poi
`python scripts/setup_db_roles.py --database boxoffice` crea i ruoli, trasferisce la proprietà, assegna i privilegi,
genera le password e le salva nel deposito, quindi prova i permessi. Infine impostare `DB_USER=boxoffice_app` in `.env`.
La password dell'amministratore (`postgres`) resta solo nel deposito: recuperarla con `get db:postgres --show` e, se
si preferisce, conservarla in un gestore di password ed eliminarla dal deposito.

**TMDB.** Con `tmdb_read_token` (il «API Read Access Token» del tuo account TMDB) la richiesta usa l'header
`Authorization: Bearer` e il token non compare mai nell'URL; in mancanza si ripiega sulla chiave API (`tmdb_api_key`).

**Permessi dei file.** `scripts/harden_permissions.ps1` limita `.env`, `backups/` e `logs/` al solo tuo utente (più
SYSTEM e Administrators): per ereditarietà erano leggibili anche da altri gruppi locali.

**Rete.** PostgreSQL ascolta solo su `localhost` (`listen_addresses = 'localhost'`, attivo e verificato: la porta 5432
risulta in ascolto solo su `127.0.0.1`/`::1`, controllabile con `Get-NetTCPConnection -LocalPort 5432 -State Listen`).
Se in futuro serve cambiarlo, richiede `ALTER SYSTEM` più un riavvio del servizio da un PowerShell **come
amministratore** (`Restart-Service postgresql-x64-18`): la sessione di sviluppo di questo progetto di solito non ha i
permessi per farlo da sola.

**GitHub.** Attivare a mano *Settings → Code security → Secret scanning* e *Push protection* del repository.

**Cosa NON protegge.** Il deposito credenziali difende da fughe del file (backup, sincronizzazioni, repository, altri utenti o gruppi locali) ma non da un programma malevolo che gira **con il tuo stesso account**: quello può chiedere al deposito le stesse password che chiede la pipeline. Per questo il danno massimo di quelle credenziali è limitato dai ruoli a privilegi minimi, e la password del superutente non è usata dall'applicazione.

## Installazione

Da PowerShell, nella root del progetto:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Esecuzione

### Inizializzazione e migrazioni del database

```powershell
python scripts/migrate.py            # applica le migrazioni mancanti
python scripts/migrate.py --status   # mostra lo stato senza modificare nulla
```

Lo schema è definito solo dalle migrazioni in [`migrations/`](migrations/) (tracciate nella tabella
`schema_migrations`). L'applicazione non esegue più DDL: se ci sono migrazioni da applicare,
bootstrap e caricamento weekly si fermano con un errore che indica di eseguire `migrate.py`.
Una migrazione già applicata non va mai modificata (il checksum viene verificato): se ne crea una nuova.
`python init_db.py` resta come alias di `migrate.py`. Le migrazioni girano con il ruolo `owner` (l'unico con DDL) e, a
migrazioni finite, `migrate.py` riapplica i privilegi dei ruoli `app` e `ro` (vedi «Sicurezza e credenziali»).

### Pipeline completa

```powershell
python main_v3.py
```

### Esecuzione delle fasi separatamente

```powershell
python scripts/bootstrap.py   # opzionale: top film per incasso mondiale
```

5. Esegui il caricamento weekly separatamente:

```powershell
python scripts/weekly_run.py
```

6. Backfill storico (**limitato**): ComingSoon non ha un archivio consultabile e ignora i
   parametri data, servendo sempre la classifica corrente. Il backfill carica quindi solo le
   settimane che la pagina contiene davvero e salta (con un warning) tutte le altre, senza
   rietichettare la classifica corrente con date passate. Per costruire lo storico occorre
   eseguire `weekly_run.py` ogni settimana (giovedì–lunedì) oppure usare un'altra fonte.

```powershell
python scripts/backfill_historical_weekly.py --start-date 2026-09-18 --weeks 1
```

Per esperimenti usare il database di sviluppo, senza toccare quello reale
(`DB_NAME` da ambiente ha la precedenza su `.env`; `boxoffice_dev` va creato una volta
con `CREATE DATABASE` e inizializzato con `python init_db.py`):

```powershell
$env:DB_NAME = "boxoffice_dev"; python scripts/weekly_run.py
```

7. Collega i film ai film TMDB (`movie_id`):

```powershell
python scripts/resolve_matches.py              # abbina i film nuovi
python scripts/resolve_matches.py --dry-run    # valuta senza scrivere
python scripts/resolve_matches.py --review     # mostra i match incerti con i candidati
python scripts/resolve_matches.py --set 2 --tmdb-id 920   # conferma a mano (id di source_movies da --review)
python scripts/resolve_matches.py --no-match 28            # il film non esiste su TMDB
python scripts/resolve_matches.py --retry                  # riprova anche da_rivedere / senza_match
```

Per ogni film si cerca su TMDB in italiano e i migliori 3 candidati vengono valutati con il titolo
(anche originale e alternativi IT), la data di uscita in Italia pubblicata da TMDB (o, in mancanza, quella di
uscita generale) confrontata con quella stimata dalla classifica (`week_start − 7·(settimane − 1)`), e la popolarità.
Il match è **automatico** solo se il punteggio è ≥ 0.85 e il migliore ha almeno 0.10 di margine sul secondo;
tra 0.55 e la soglia va in **revisione** (`needs_review`, con i candidati in `match_candidates`); sotto è `no_match`.
I match manuali non vengono mai modificati dal resolver. Le righe caricate prima dell'introduzione degli ID
ComingSoon vengono collegate per titolo (`legacy:<titolo>`), adottando i `movie_id` già presenti.

Se la connessione al database cade a metà elenco, il resolver si ferma subito (non prova gli altri film sulla
stessa connessione rotta, evitando di riempire l'output con lo stesso errore ripetuto) e segnala con
`summary.stopped_early`; `resolve_matches.py` in quel caso stampa un avviso ed esce con codice 1, così basta
rieseguire il comando per riprendere dai film rimasti. Un guasto TMDB o di dati per un singolo film, invece,
non interrompe gli altri: resta un `[errore]` per quel film e il resolver continua.

8. Verifica il contenuto della tabella e la copertura dei `movie_id`:

```powershell
python scripts/verify_db.py
```

### Esecuzione pianificata (Windows)

ComingSoon **non ha archivio**: una settimana non caricata non si recupera. La pipeline va quindi eseguita ogni
settimana. `scripts/register_weekly_task.ps1` registra un'attività dell'Utilità di pianificazione che esegue
`scripts/run_weekly.ps1` (pipeline + health check) **ogni lunedì e venerdì alle 12:00**: la classifica del weekend
(giovedì–domenica) compare entro lunedì e resta fino al weekend dopo, quindi il venerdì è una rete di sicurezza per il
caso in cui il PC fosse spento lunedì. L'upsert è idempotente, quindi rieseguire non crea duplicati.

```powershell
.\scripts\register_weekly_task.ps1              # registra (lun e ven alle 12:00)
.\scripts\register_weekly_task.ps1 -Time 09:30  # altro orario
.\scripts\register_weekly_task.ps1 -Remove      # rimuove l'attività
Start-ScheduledTask -TaskName "NewBoxOffice-WeeklyRun"   # avvio manuale
```

L'attività gira come l'utente corrente **solo con la sessione aperta**, senza privilegi elevati né password salvata;
se il PC era spento all'ora prevista parte appena possibile (`StartWhenAvailable`). Ogni esecuzione scrive un log in
`logs/weekly_<data>.log` (conservati 90 giorni, cartella ignorata da git). Il codice di uscita è quello della pipeline
(o dell'health check): compare come «Ultimo risultato» nell'Utilità di pianificazione.

### Notifica sui guasti

Dopo pipeline e health check, `run_weekly.ps1` chiama `scripts/notify.py`, che non fa nulla se non c'è nessun guasto
(coerente con `health_check.py`: i soli WARN — es. le settimane storiche già note come perse — non generano notifiche
a ogni esecuzione). Se la pipeline esce con un codice diverso da 0 o l'health check trova un FAIL:

- **notifica desktop** (Centro notifiche di Windows), sempre tentata: funziona quando l'attività gira (sessione
  aperta), senza configurazione;
- **webhook** opzionale, se è configurato il segreto `notify_webhook_url` (formato compatibile con Slack e Discord):

```powershell
python scripts/manage_secrets.py set notify_webhook_url
```

Il messaggio include le righe più rilevanti del log (errori/traceback, o le ultime righe se non ce ne sono). Un
guasto nella notifica stessa non fa fallire `run_weekly.ps1` né nasconde il guasto originale: viene solo annotato nel
log.

### Controlli di salute

```powershell
python scripts/health_check.py            # esce con 1 se c'è almeno un FAIL
python scripts/health_check.py --strict   # considera fallimento anche i WARN
```

Controlla: età e esito dell'ultimo run, ultima settimana presente (e numero di righe), settimane mancanti nelle
ultime 12, coerenza di `movie_id` tra `weekly_box_office` e `source_movies`, righe senza film sorgente, coda dei
match da abbinare/rivedere, copertura dei `movie_id` nell'ultima settimana e anomalie di sorgente (classifica non
ordinata per incasso, totale inferiore al weekend). I FAIL indicano una pipeline ferma o dati incoerenti; i WARN
sono cose da guardare (es. le settimane storiche perse, che restano segnalate finché rientrano nella finestra).

### Recupero di settimane mancanti da Wayback

Se una settimana non è stata caricata (PC spento, guasto), ComingSoon non la serve più. L'unica via è uno snapshot
dell'Internet Archive:

```powershell
python scripts/recover_from_wayback.py --dry-run   # cosa si troverebbe, senza scrivere
python scripts/recover_from_wayback.py             # scrive le settimane recuperabili
python scripts/resolve_matches.py                  # collega i film nuovi a TMDB
```

Lo script cerca i buchi come `health_check.py`, elenca gli snapshot di `comingsoon.it/cinema/boxoffice` e per ogni
settimana prova i più recenti nella finestra in cui quella classifica era online (da domenica a domenica dopo il
weekend). Uno snapshot è accettato solo se la settimana **scritta nella pagina** coincide e ha almeno 10 righe: la
data dello snapshot serve solo a sceglierlo, mai a etichettare i dati. Le richieste sono poche, con pause,
`User-Agent` senza dati personali e nuovi tentativi con attese crescenti (il servizio dà spesso 503). I run sono
registrati con `pipeline_name = 'weekly_box_office_recovery'` (non contano per la freschezza dell'health check) e la
pagina archiviata resta in `raw_snapshots`. Wayback ha pochi snapshot: nel periodo luglio–settembre 2026 solo 3, quindi
non ogni settimana è recuperabile. **Non usare Box Office Mojo** come fonte alternativa: il suo `robots.txt` vieta
l'accesso automatico e i dati sono convertiti in dollari.

### Buchi noti

Una settimana mancante che né la pipeline né Wayback riescono a recuperare si registra, con il motivo, nella tabella
`known_gaps`: da quel momento l'health check la mostra come nota e non come WARN.

```powershell
python scripts/mark_gap.py --week 2026-11-26 --reason "PC spento, nessuno snapshot Wayback"   # il giovedì della settimana
python scripts/mark_gap.py --list
python scripts/mark_gap.py --remove 2026-11-26                                                # richiede il ruolo owner
```

### Report per singolo film

```powershell
python scripts/film_report.py --film "L'Estranea" --compare "Zustissia" "Altro film" --usd-per-eur 1.08 --out out/estranea
```

Genera `report.pdf` (A4, linee guida grafiche SpacchiCinema) con scheda del film, spunti, grafici e tabella dei weekend.
Legge il database con il ruolo di sola lettura; `--csv` permette di provarlo senza database. Serve `latexmk` con
`xelatex` (MiKTeX); il testo corrente usa Century Gothic se installato, altrimenti DejaVu Sans. Il film si cerca per
titolo (non per `movie_id`) e il report si ferma se l'abbinamento TMDB è incerto o se le settimane sono in unità
diverse (incasso fino a novembre 2026, spettatori da dicembre). Le anteprime (prima settimana ripetuta) sono escluse da
debutto e variazioni, e i salti di numerazione di ComingSoon con date consecutive sono rinumerati: entrambi i casi
compaiono nelle note del PDF. Il grafico di confronto c'è solo se ci sono altri film con il secondo weekend. La cartella
`out/` è esclusa da git.

### Vista per le analisi

`v_weekly_enriched` unisce classifica, film TMDB e stato del match (titolo TMDB e originale, generi, durata,
budget, incasso mondiale, `gross_per_screen`, `match_status`…): è il punto di accesso consigliato per report e
query, così i cambi di schema non rompono le analisi.

```sql
SELECT rank, external_movie_title, tmdb_title, weekly_gross, gross_per_screen
FROM v_weekly_enriched WHERE week_start = (SELECT max(week_start) FROM weekly_box_office) ORDER BY rank;
```

## Note tecniche
- `WeeklyBoxOfficeService` gestisce ingestion run, salvataggio della pagina grezza e upsert tramite `WeeklyBoxOfficeRepository`.
- `python main_v3.py` esegue il caricamento weekly e poi la risoluzione dei match.
- Il caricamento weekly non richiede più `PYTHONPATH` quando gli script sono eseguiti direttamente.

## Test e Continuous Integration

La suite usa `unittest` e sostituisce le dipendenze dal database con repository
fittizi. Perciò i test non richiedono PostgreSQL, TMDB o un file `.env`:

```powershell
python -m unittest discover --start-directory tests --verbose
```

I test di integrazione (`tests/test_db_integration.py`) sono saltati di default. Con
`RUN_DB_TESTS=1` usano il ruolo `boxoffice_test` (dal deposito credenziali; in CI l'utente configurato) per creare un database temporaneo
`boxoffice_test_<random>`, applicarvi le migrazioni ed eliminarlo al termine, senza toccare
il database configurato:

```powershell
$env:RUN_DB_TESTS = "1"; python -m unittest tests.test_db_integration -v
```

Il workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) esegue la suite a ogni push e pull request
con un **servizio Postgres 18** e `RUN_DB_TESTS=1`, quindi anche i test di integrazione girano in CI (con valori
fittizi: nessun segreto reale). Poi verifica che le migrazioni si applichino da zero e siano idempotenti, ed esegue
`bandit` e `pip-audit`. Usa **Python 3.14**, la stessa versione dell'ambiente locale (compresa l'attività
pianificata): versioni diverse tra CI e locale vorrebbero dire che "i test passano" non garantisce la stessa cosa
nei due posti. Installa le dipendenze di [`requirements.txt`](requirements.txt), usa il caching di pip e limita i
permessi del job alla sola lettura del repository.

**La CI gira solo su GitHub**, non in locale: il workflow non è uno script ma un file YAML che orchestra una macchina
Linux e un container Postgres usa-e-getta forniti da GitHub. In locale si può eseguire lo stesso comando dei test e,
separatamente, `bandit`/`pip-audit`, ma non il file YAML in sé: per farlo servirebbe Docker Desktop e lo strumento
[`act`](https://github.com/nektos/act) (non installati su questa macchina).

### Consegna continua (CD)

La pipeline dati gira sul PC locale (attività pianificata + PostgreSQL locale), quindi non esiste un server su cui
"deployare" da GitHub e non c'è un runner self-hosted: la CD è volutamente leggera.

- **Sito vetrina** ([`boxoffice-site`](https://github.com/Marco967a/boxoffice-site)): `run_weekly.ps1` spinge il JSON dei
  KPI su `main` e Cloudflare ricostruisce. Il controllo che blocca un JSON malformato è `validate_payload()` in
  `scripts/export_site_data.py`, eseguito **prima** del push (se fallisce non viene scritto nulla). La CI del sito
  (`astro build`) controlla il resto, e il job `smoke` verifica che il sito pubblico serva il `generated_at` appena
  pubblicato: in caso contrario GitHub segnala il workflow fallito.
- **Release**: un tag `vX.Y.Z` avvia [`release.yml`](.github/workflows/release.yml), che pretende una CI riuscita sul
  commit taggato (non rilancia i test), crea la GitHub Release con le note generate e allega il manuale PDF. Per
  pubblicarla, dopo che la CI del commit è verde: `git tag v1.0.0; git push origin v1.0.0`.
- **Dependabot** (`.github/dependabot.yml`, in entrambi i repo): PR settimanali raggruppate per `pip`/`npm` e
  `github-actions`, con le major escluse (vanno valutate a mano). Le PR passano dalla CI; le unisci tu.
- **Aggiornare l'installazione locale** dopo una release o un merge (dalla radice del repo, con il venv attivo):

```powershell
git pull
python -m pip install -r requirements.txt
python scripts\backup_db.py
python scripts\migrate.py
python scripts\health_check.py
```

## Schema dati

### `movies`

Contiene i dettagli dei film provenienti da TMDB. L'ID TMDB è la chiave
primaria e i caricamenti successivi aggiornano i valori esistenti.

### `weekly_box_office`

Una riga per film, fonte, territorio e settimana. La chiave unica è
`(source_name, territory, week_start, title_key)`, dove `title_key` è una colonna generata
(`lower(btrim(external_movie_title))`): una differenza di maiuscole o di spazi ai bordi tra una settimana e
l'altra aggiorna la riga esistente invece di crearne una nuova (`external_movie_title` resta comunque
l'ultimo valore visto, aggiornato a ogni upsert). Il `rank` è un attributo, quindi una classifica rivista
aggiorna le righe esistenti invece di sovrascrivere il film sbagliato.
`movie_id` è una FK verso `movies(id)` (`ON DELETE SET NULL`) e un nuovo caricamento non lo azzera mai;
`source_movie_ref` punta al film della sorgente in `source_movies`.
Dal 17 dicembre 2026 ComingSoon pubblica gli spettatori del weekend e non più l'incasso: `weekend_admissions` e
`total_admissions` (migrazione 008) li conservano, mentre `weekly_gross` resta per lo storico e per le settimane nuove
è vuoto (mai stimato). `total_gross`, il totale in euro, c'è in entrambi i formati.

### `match_candidates`

Candidati TMDB valutati per i film in `needs_review` (punteggio complessivo, di titolo e di data), usati da
`resolve_matches.py --review`.

### `source_movies`

Film come li conosce la sorgente (per ComingSoon l'ID nell'URL `/film/<slug>/<id>/scheda/`) e il loro
legame con `movies.id`: `movie_id`, `match_status` (`unmatched`, `auto`, `manual`, `needs_review`,
`no_match`), `match_method`, `match_confidence`. L'ingestion inserisce i film ma non decide i match.

### `raw_snapshots`

Pagina grezza scaricata a ogni run settimanale (URL, SHA-256, HTML), collegata a `ingestion_runs`.
Viene salvata anche se il caricamento fallisce, così si può rielaborare senza riscaricare.

### `ingestion_runs`

Registra pipeline, fonte, stato, timestamp, numero di record letti e scritti
ed eventuali errori.

### `known_gaps`

Settimane mancanti e non recuperabili, con il motivo (migrazione 009). Chiave `(source_name, territory, week_start)`.
Si scrive con `scripts/mark_gap.py`; l'health check le mostra come note e non come WARN.

## Ciclo di vita e retention dei dati

Ogni store che scrive su disco o su tabella ha una decisione di retention esplicita, non solo
implicita nel codice:

| Store | Cosa contiene | Tasso di crescita | Decisione |
|---|---|---|---|
| `backups/` | dump `pg_dump` manuali prima di operazioni rischiose | irregolare, manuale | **automatica**: `backup_db.py` tiene 30 giorni e comunque almeno gli ultimi 3 dump (`--keep-days`/`--keep-min`) |
| `raw_snapshots` | pagina HTML grezza, solo dai run di recupero Wayback (non dai run settimanali normali) | poche righe, solo quando serve un recupero | **conservare indefinitamente**: volume minimo, valore di audit/replay (confronto riga per riga tra settimane recuperate e in quarantena) |
| `weekly_box_office_quarantine` | le righe false del backfill originale, tabella di sola lettura per l'app (nessun `INSERT` dalla pipeline) | statica, non cresce più | **conservare indefinitamente**: è l'audit trail dell'incidente che ha motivato l'intero audit dati |
| `ingestion_runs` | log di ogni esecuzione pipeline (stato, tempi, errori) | poche righe a settimana | **conservare indefinitamente**: volume trascurabile anche su anni, è il log di audit della pipeline |
| `logs/weekly_*.log` | log testuali di `run_weekly.ps1` | una manciata a settimana | **90 giorni**, cancellazione automatica dentro `run_weekly.ps1` |

`backups/` è l'unico store con crescita davvero illimitata (creato a mano prima di ogni operazione
rischiosa, mai svuotato): per questo è l'unico con pulizia automatica nel codice. Gli altri store
sono log/audit trail a bassissimo volume: per quelli la retention corretta è "per sempre finché non
diventano un problema reale", scritta qui esplicitamente invece di restare una scelta implicita.

## Cronologia del progetto

La cronologia seguente riassume i principali cambiamenti rilevati nei commit:

| Commit | Data | Evoluzione |
| --- | --- | --- |
| `25a5450` | 2026-06-16 | Primo pipeline completo: parser ComingSoon, servizi, repository e configurazione iniziale. |
| `e3ca6f5` | 2026-07-13 | Correzione del parser e passaggio dai dizionari al dataclass `WeeklyBoxOfficeRecord`. |
| `7e2ce94` | 2026-07-13 | Ulteriori correzioni a date, parser e gestione degli oggetti. |
| `bef234d` | 2026-07-14 | Allineamento della logica di inserimento weekly con l'upsert del repository. |
| `09a748a` | 2026-07-14 | Refactoring dell'accesso ai dati weekly e aggiunta di `verify_db.py`. |
| `6065b1a` | 2026-08-05 | Debug e pulizia del comportamento del pipeline. |
| `ae7a156` | 2026-08-07 | Rimozione di colonne non più utilizzate dallo schema weekly. |
| `6b31f28` | 2026-08-07 | Estensione del parser per serie storiche e aggiunta di una CLI di backfill. |
| `133c19f` | 2026-08-09 | Ampliamento dei test del parser e del servizio weekly. |
| `f1ca827` | 2026-08-10 | Introduzione della suite di test. |
| `407faa1` | 2026-08-24 | Debug del servizio weekly e aggiunta dei test di regressione attualmente presenti. |

I riferimenti sono abbreviazioni degli hash Git e possono essere approfonditi
con `git show <commit>` o `git log --all --oneline`.

## Limitazioni e prossimi passi

- Aggiungere test unitari mirati per `parse_italian_date()` e
  `extract_week_range()`.
- Aggiungere test del parser con fixture HTML, evitando dipendenze dal sito
  remoto durante i test.
- ~~Valutare logging e retry con backoff per rate limit o indisponibilità delle sorgenti esterne.~~
  Fatto per TMDB e Wayback (`app/http_retry.py`); ComingSoon (`fetch_comingsoon_weekly_boxoffice`) resta senza retry.
- Separare ulteriormente le CLI dalle utility di orchestrazione.
- ~~`requirements.txt` non ha un limite superiore di versione né hash.~~ Aggiunto il limite (`<major successiva`,
  vedi commento in cima al file): una major nuova va scelta di proposito con un bump manuale, non installata
  per caso. Resta senza un lockfile con hash: per queste dimensioni aggiungerebbe uno strumento (pip-tools/uv)
  senza un beneficio proporzionato.
