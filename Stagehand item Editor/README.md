# Stagehand Item Editor

Fai doppio clic su **Avvia.bat**. L'editor apre `../Stagehand/Catalogue.json` e importa i tipi di link da `../Stagehand/LinkTypes.py`. Mantieni le due cartelle affiancate. Blender può restare chiuso.

Per avviarlo da terminale usa `python -B editor.py`. Puoi anche passare il percorso di un catalogo come primo argomento. Su un'altra macchina installa Python 3.11 e le dipendenze con `python -m pip install -r requirements.txt`.

## Modificare il catalogo

1. Cerca un item per nome, ID o tag. Con **Apri** (Ctrl+O) puoi caricare un altro catalogo.
2. Cambia i campi a destra oppure scegli **+ Nuovo** (Ctrl+N) o **Duplica**. L'ID resta fisso per gli item esistenti. I nuovi ricevono il primo numero successivo all'ID massimo.
3. Per un nuovo item indica nome e modello. **Sfoglia** accetta GLB e glTF. Per mantenere portabile il catalogo, metti prima il modello in `Stagehand/Models`. L'editor salva il percorso e non copia i file 3D. Cerca i modelli prima accanto al JSON, poi nella cartella di Stagehand.
4. Separa i tag con virgole. **Altri campi** permette di modificare in JSON le proprietà aggiuntive, inclusi i parametri audio.
5. Le modifiche restano in memoria quando cambi item. **Salva** (Ctrl+S) scrive l'intero catalogo sul file aperto. **Salva con nome** (Ctrl+Maiusc+S) crea una copia e continua a lavorare su quella. Il salvataggio verifica i dati e sostituisce il file con una scrittura atomica.

## Modello e link

| Comando | Effetto |
| --- | --- |
| Trascina col tasto centrale | Orbita attorno al modello |
| Maiusc + trascinamento col centrale | Sposta la vista |
| Rotella | Zoom |
| **Inquadra** o F con la vista attiva | Ripristina la vista |
| Clic su un numero | Seleziona un link |
| **Sposta** + trascinamento col sinistro su una freccia | Trasla il link lungo X (rosso), Y (verde) o Z (blu) del modello |
| **Ruota** + trascinamento col sinistro su un anello | Ruota il link attorno all'asse del colore corrispondente |
| Esc durante un trascinamento | Ripristina la posa iniziale del link |
| **Vista** | Mostra l'orientamento di tutti i link senza le maniglie |
| Maiusc + clic sul modello | Sposta il link selezionato sulla superficie, mantenendo la rotazione |

**Studio** applica un materiale neutro all'anteprima. Disattivalo per vedere i materiali originali. **Link** mostra o nasconde gli indicatori, compresi quelli dietro la geometria. Se più indicatori si sovrappongono, usa il menu numerato del pannello di destra.

Usa **+ Link** per creare un link all'origine. **Duplica** nel pannello dei link copia il link selezionato. Scegli prima il tipo, che suggerisce forma e rotazioni ammesse. Poi regola posizione, rotazione, raggio e altri parametri. Le distanze sono in metri e gli angoli in gradi XYZ. Premi Invio o esci dal campo per applicare un numero. La freccia arancione **DIR** indica la direzione (+Y locale). La freccia turchese **UP** indica l'alto (+Z locale). Ruotando il link attorno alla sua direzione, UP mostra la rotazione residua. Se una freccia è allineata alla vista e si accorcia troppo, orbita leggermente per afferrarla.

Il campo `posdir` contiene la posizione XYZ seguita dal quaternione XYZW. **Modifica…** nella sezione Quaternione mostra e accetta le quattro componenti a piena precisione. I tre angoli di Eulero sono un secondo modo di impostare l'orientamento. Le traslazioni lasciano inalterate le quattro componenti. Gli anelli applicano la rotazione al quaternione iniziale e normalizzano il risultato.

**Rimuovi** elimina il link selezionato e scala gli indici successivi. L'editor aggiorna i riferimenti delle varianti interne e scarta le personalizzazioni del link eliminato. Le varianti restano nel JSON e non sono item modificabili separatamente. Prima di usare un catalogo aggiornato controlla gli eventuali riferimenti agli indici in `Recipes.json` e nei progetti Blender, che l'editor non modifica.

## Test

Esegui `python -B -m unittest -v test_editor` da questa cartella. I test usano il catalogo del repository e salvano solo in una cartella temporanea.
