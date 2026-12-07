# Passaggio di contesto: video dimostrativo di HIVE

Documento di handoff per continuare il lavoro con Vibe Code (estensione VS Code o CLI). Copiare questo testo come primo messaggio della sessione, oppure committarlo nella repository come `CONTEXT.md` e chiedere all'agente di leggerlo.

## Progetto

Video dimostrativo di HIVE (Holistic Injury Visualization Environment) per pubblico non tecnico: manager, revisori accademici, possibili partner industriali. L'obiettivo è mostrare l'utilità dello strumento, non il suo funzionamento operativo.

## Stato (dicembre 2026)

La pipeline di post-produzione è completa e committata su `main` nella repository https://github.com/StefanoTomassi/video-production:

- `postprod.py`: montaggio in tre passaggi (elaborazione scene con ritaglio e sovrimpressioni; concatenazione con transizioni xfade e musica; export web 720p). Opzioni `--dry-run` e `--keep-work`.
- `make_assets.py` e `render_utils.py`: generazione programmatica di cartelli, sovrimpressioni e miniatura (Pillow, stile scuro tecnico).
- `config.json`: testi, tempi e parametri; unica fonte di modifica, nessun intervento sul codice.
- `requirements.txt` (solo Pillow), `.gitignore`, `README.md` (istruzioni complete), `tests/test_mock.py`.

La logica è collaudata con ffmpeg simulato: tutti i test superati (offset xfade 7,3 / 20,6 / 37,9 / 67,2 / 81,5 s, durata totale 91,5 s, valori di ritaglio, sovrimpressioni, fallback a tagli netti, gestione dell'audio assente).

## Specifiche del video

| Parametro | Valore |
| --- | --- |
| Durata | 90-110 s (montaggio attuale: 91,5 s) |
| Lingua dei testi a schermo | Inglese |
| Voce narrante | Assente; testo a schermo e musica |
| Stile | Scuro tecnico (sfondo scuro, tipografia chiara, accenti minimali) |
| Risoluzione | 1920x1080, 30 fps, yuv420p |
| Formato | MP4 (H.264 + AAC), versione web 720p sotto 10 MB |
| Focus | Sistemi di ritenuta: curve probabilistiche di rischio infortuno su base AIS e confronto tra varianti di progettazione |

## Architettura

Python standard library + Pillow per la grafica + ffmpeg da riga di comando per il montaggio (moviepy scartato: non installabile nell'ambiente di sviluppo). Su Windows: `winget install --id=Gyan.FFmpeg -e`, quindi chiudere e riaprire il terminale; dipendenze Python con `pip install -r requirements.txt`.

## Storyboard

1. Cartello di apertura (8 s): `HIVE - Holistic Injury Visualization Environment`, sottotitolo `Open-source analysis of virtual crash simulations`.
2. Incidente (clip `raw/scene2_crash_replay.mp4`, take 14 s): replay pyVista dello scenario. Sovrimpressione: `From raw simulation to full accident replay`.
3. Estrazione dati (clip `raw/scene3_data_extraction.mp4`, take 18 s): caricamento binout e plotting. Sovrimpressione: `All simulation outputs, extracted automatically`.
4. Sistemi di ritenuta, cuore del video (clip `raw/scene4_restraint_systems.mp4`, take 30 s): curve di rischio AIS e confronto varianti. Sovrimpressioni: `Restraint systems: probabilistic injury risk`, poi `Compare design choices quantitatively`.
5. Esplorazione DOE (clip `raw/scene5_doe_exploration.mp4`, take 15 s): spazio dei parametri. Sovrimpressioni: `Explore the design space`, poi `Find the safest configuration`.
6. Cartello di chiusura (10 s): `HIVE - Free and open source (GPLv3)`, URL della repository HIVE.

Registrazione: OBS Studio, 1080p, 30 fps, senza audio, tema scuro, notifiche disattivate, mouse lento, 2 s di margine iniziale e finale per clip (il ritaglio è già configurato in `config.json`).

## Musica

Strumentale royalty-free senza attribuzione obbligatoria, catalogo Pixabay (ricerca: "minimal technology ambient"). Tracce proposte da confermare dopo ascolto: "Minimal Ambient Technology" di AleXavesa, "Ambient Technology" di The_Mountain, "Digital Technology" di Monume. Salvare la scelta come `assets/music.mp3` (facoltativa: senza traccia il video resta muto, con avviso).

## Prossimi passi

1. Installare ffmpeg e Pillow, verificare con `ffmpeg -version`.
2. Scegliere la traccia e salvarla in `assets/music.mp3`.
3. Registrare le quattro clip in `raw/` con i nomi del precedente paragrafo.
4. Eseguire `python make_assets.py` e `python postprod.py`.
5. Revisione sui fotogrammi chiave tramite schermate (i file video non si possono caricare in chat); correzioni di testi e tempi solo in `config.json`.

## Pubblicazione (doppio canale)

- YouTube: caricare `HIVE_demo_1080p.mp4`, miniatura `assets/thumbnail.png`, titolo proposto `HIVE: Holistic Injury Visualization Environment - demo`.
- README della repository HIVE: trascinare `HIVE_demo_720p_web.mp4` nell'editor web del README per ottenere l'URL `user-attachments` da lasciare su una riga dedicata. Verificato (dicembre 2026): un MP4 committato e referenziato come immagine non viene renderizzato, e l'URL `user-attachments` non funziona come collegamento esterno (404 per i visitatori anonimi); per questo la miniatura cliccabile del README deve puntare al video YouTube, e il file a piena qualità può essere committato in `docs/`.