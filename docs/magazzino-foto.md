# Magazzino: lettore locale e riconoscimento articoli

- La fotocamera e le foto caricate sono lette prima sul dispositivo, con BarcodeDetector o ZXing.
- Un codice già presente nel reparto e nel taller dell’utente apre la scheda esistente: nessuna chiamata OpenAI, nessuna nuova foto o articolo.
- Per un articolo nuovo viene inviata solo la foto ridotta (lato massimo 1600 px) a OpenAI Responses, modello `gpt-6-luna`, senza strumenti, ragionamento disattivato, senza tentativi automatici e con `store: false`.
- L’utente verifica i dati e preme Salva. Prezzi e quantità sono manuali.
- L’articolo conserva una sola miniatura JPEG (lato massimo 240 px); il file originale non viene salvato dal server.

## Attivazione

Impostare sul server API `OPENAI_API_KEY` e facoltativamente `INVENTORY_VISION_MODEL` (predefinito `gpt-6-luna`). Non mettere la chiave nella web o nel repository. L’API deve rileggere la configurazione dopo aver impostato la chiave. Le copie di prova non usano servizi esterni salvo `PREVIEW_EXTERNAL_SERVICES=true`; gli accessi demo sono pubblici, quindi non abilitare chiavi reali nelle copie pubbliche.

Il progetto locale conserva la configurazione dei propri avviatori: questo cambio non modifica i file `.command` e non riavvia i servizi. Senza chiave, la lettura locale e la ricerca funzionano; per gli articoli nuovi si mantiene la compilazione manuale.

## Verifica

Le prove automatiche simulano OpenAI: controllo richiesta strutturata, risposta incompleta/errori, riconoscimento incerto e riuso dell’articolo senza IA. Il tempo effettivo richiede una misura con dispositivo e connessione reali.

## Caricamento multiplo

Da Nuovo articolo, Carica foto permette di selezionare fino a 20 foto. Il cliente assegna lo stesso gruppo alle immagini dello stesso articolo prima della lettura. Le foto vengono elaborate in sequenza; non esistono salvataggi automatici. Si controlla ogni scheda prima di Salva. Prezzi e quantità restano manuali: il numero di foto non è una quantità a magazzino.

Gruppi con lo stesso codice a barre, oppure la stessa marca e codice articolo, vengono riuniti; un nome generico non basta. I campi discordanti restano vuoti per la verifica. Un articolo già presente apre la sua scheda. Alla chiusura si liberano le anteprime locali; nel magazzino resta una sola miniatura per articolo. Chiudere durante la lettura interrompe la coda dopo la richiesta già in corso.
