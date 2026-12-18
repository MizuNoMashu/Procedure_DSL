# MoveIt 2 e Franka FR3

## Avvio simulato

Dalla radice di Procedure_DSL, con Docker Compose ≥ 2.24.4 e BuildKit:

```sh
./start.sh sim
```

Lo script sceglie in base all'architettura del motore Docker. Su x86-64 usa `docker-compose.yml` + `compose.sim.yaml`. Su ARM64 aggiunge `compose.sim.arm64.yaml`: MoveIt Humble nativo con OMPL e KDL, URDF e SRDF del simulatore, senza driver FCI. Usa il dominio ROS del simulatore per `/joint_states` e legge lo stato iniziale e il tavolo via HTTP. L'esecutore è Cobot simulato (`MOVEIT_EXECUTOR=cobot`); `none` permette solo il calcolo. Non è una simulazione del passaggio FCI fisico. L'avvio hardware Linux con `compose.ros.yaml` resta separato.

Comandi utili: `./sim.sh ps`, `./sim.sh logs -f moveit`, `./sim.sh stop`. Per verificare la pianificazione dalla dashboard senza inviare movimenti, a simulatore fermo in posizione iniziale: `python3 moveit_api/tests/smoke_sim.py`.

L'override avvia UI, simulatore e MoveIt senza richiedere il runtime NVIDIA dell'estrattore. Il contesto `controller` punta a `../../cobot_franka/cobot-assembly-components/cobot`. Su altre macchine impostare `COBOT_DIR` nella `.env` alla directory che contiene `app`, `src` e `requirements.txt`. Ricostruire dopo ogni modifica del controller. Senza override il default è `./cobot`: anche per il servizio fisico impostare `COBOT_DIR` al repository aggiornato.

1. Aprire http://localhost:8000/cobot, acquisire la sessione e collegare il simulatore. Aprire http://localhost:8090 per vedere il braccio.
2. Impostare la quota dal pannello Simulator. Controllare `http://localhost:8090/state` (`q`, `contact_z`, `table_bounds`, `age_sec`) e `http://localhost:5002/moveit/status` (`ready`, `mode`, `target`). In modalità `cobot` il target atteso qui è `simulator`. Confrontare i giunti per nome con `/moveit/state`.
3. Pianificare prima un piccolo spostamento articolare. **Plan** non deve muovere il braccio. **Esegui piano** invia al controller la traiettoria completa. A fine movimento confrontare i giunti col punto finale. Ripianificare dopo ogni variazione di posa, attrezzaggio o piano.
4. Provare un obiettivo dentro il tavolo usando solo Plan. MoveIt deve rifiutare la posa oppure trovare una soluzione entro le tolleranze che non intersechi il volume. Verificare che la posa TCP restituita da `/moveit/pose` sia coerente con `ee` del viewer prima di usare obiettivi cartesiani.

## Configurazione `.env`

| Variabile | Significato |
|---|---|
| `MOVEIT_EXECUTOR=none` | Solo piano: esecuzione MoveIt disabilitata. Non disabilita gli altri comandi diretti del cobot. |
| `MOVEIT_EXECUTOR=cobot` | Default. Il servizio cobot è l'unico proprietario della connessione FCI. MoveIt usa `USE_FAKE_HARDWARE=true` e lo start esplicito inviato dalla UI. |
| `MOVEIT_EXECUTOR=ros` | Esecuzione nativa dall'interfaccia manuale o API tramite `/execute_trajectory`. Usa lo stato ROS. Incompatibile con `ROBOT_STATE_URL`: il fake hardware ROS non è il simulatore del viewer. |
| `USE_FAKE_HARDWARE=true` | In modalità ROS muove il modello ROS. Con `false` il driver ROS si collega a `FRANKA_ROBOT_IP`; senza lease dinamica Cobot non deve detenere la FCI. `compose.ros.yaml` configura il passaggio esclusivo Cobot→MoveIt. |
| `MOVEIT_PLAN_TTL=60` | Validità dell'ultimo piano ROS in secondi (massimo 3600). |
| `MOVEIT_DRIVER_LAZY=true` | Avvia il driver hardware solo per il ciclo plan→execute; richiede `MOVEIT_EXECUTOR=ros`, `USE_FAKE_HARDWARE=false` e `COBOT_DELEGATION_URL`. Configurato da `compose.ros.yaml`. |
| `SIM_CONTACT_Z` | Quota superiore iniziale in metri rispetto a `fr3_link0`. Vuoto = piano disattivato. Modificabile dalla UI. |
| `SIM_TABLE_BOUNDS=0.15,1.0,-0.8,0.8,0.05` | Esempio `xmin,xmax,ymin,ymax,spessore` in metri. Sostituire con le misure effettive. Evitare che un tavolo rialzato inglobi la base. |
| `MOVEIT_TABLE_Z` | Quota superiore statica senza simulatore, con gli stessi limiti XY. Vuoto = nessun tavolo aggiunto. Non viene letta dal controller fisico. |
| `MOVEIT_EEF_LINK`, `MOVEIT_GROUP_NAME` | Override dei valori SRDF. Il simulatore usa `fr3_hand_tcp` con Franka Hand (103,4 mm dalla flangia). |
| `MOVEIT_NS`, `MOVEIT_RVIZ`, `ROS_DOMAIN_ID`, `SIM_ROS_DOMAIN_ID` | Namespace, RViz (default spento), domini ROS separati (10 e 20). Il simulatore trasferisce lo stato via HTTP. |

### Esecuzione nativa sul Franka fisico

In questa modalità **Plan** produce un piano senza muovere il robot; **Esegui con MoveIt** invia il piano salvato a MoveIt (`ExecuteTrajectory`). La dashboard e l'API Cobot restano attive. Quando si pianifica, Cobot chiude la connessione libfranka, MoveIt avvia il driver hardware e prende la FCI; al completamento dell'esecuzione, o alla scadenza del piano, il driver si arresta prima che Cobot si riconnetta. Le chiamate che richiedono il controllo diretto del braccio vengono rifiutate durante la lease.

Se `/moveit/status` indica `cobot_handoff: true`, la dashboard offre anche punto-punto e Fly dopo Plan. La scelta di uno di questi comandi consuma il `plan_id` con `POST /moveit/handoff`, attende la riconnessione e verifica lo start prima dell'invio a Cobot. Un nuovo Plan sostituisce quello precedente. Con driver ROS permanente non è possibile passare la FCI a Cobot.

Nel [Trajectory Builder](http://localhost:8000/trajectory-builder) ogni passo MoveIt pianifica dallo stato letto al momento di eseguirlo. **Automatico** usa ROS con delega oppure il controller temporizzato Cobot nel simulatore. Per singolo passo puoi selezionare anche tempi MoveIt via Cobot, Fly o punto-punto. I passi diretti e il gripper richiedono Cobot pronto. Il Pick & Place usa la scelta automatica. Se il piano scade, il passaggio FCI fallisce, arriva STOP o manca conferma del movimento, la sequenza si interrompe. Tenere aperta la pagina durante la sequenza.

```sh
./start.sh real
```

Configurare `COBOT_DIR` e `FRANKA_ROBOT_IP` nella `.env` della macchina Linux. Con la delega, **Cobot · tempi MoveIt** restituisce la FCI a Cobot e gli invia il piano temporizzato, come **Esegui piano** in simulazione. **Esegui con MoveIt** usa invece il driver ROS nativo.

`compose.ros.yaml` mette MoveIt sulla rete host, necessaria per il traffico FCI, abilita la delega interna Cobot→MoveIt e imposta `USE_FAKE_HARDWARE=false`. L'API MoveIt è disponibile sull'host a `http://localhost:5000`, Cobot a `http://localhost:5001` e UI a `http://localhost:8000`. Connettere il robot dalla dashboard prima di inviare un piano. Se il piano non viene eseguito, la lease scade secondo `MOVEIT_PLAN_TTL` (default 60 secondi). Se l'esecuzione va in timeout o il suo esito è incerto, la FCI resta a MoveIt: verificare che il robot sia fermo prima di chiamare manualmente `POST /moveit/release`.

Il piano è un `CollisionObject` nel diff della singola richiesta: non è un ostacolo persistente in RViz. Il viewer e il modello di contatto usano gli stessi limiti XY. La simulazione dei contatti riguarda TCP/punta, non tutti i link. La geometria degli altri oggetti, gli utensili personalizzati e le telecamere non sono acquisiti automaticamente. Per le Jetson servono trasformazioni TF calibrate nel frame base e un aggiornamento esplicito della planning scene.

## Esecuzione

`POST /moveit/plan-joint`, `/moveit/plan-named`, `/moveit/plan-pose` e `/moveit/plan-cartesian` restituiscono `trajectory`, `executor` e, in modalità ROS, `plan_id`. `speed_factor` scala la pianificazione. Le richieste non avviano movimenti.

- **Cobot:** `POST /api/motion/execute-timed` con il contenuto di `trajectory` e sessione attiva. `202` indica accettazione: verificare `last_operation` su `/api/robot/status`. Sono richiesti 7 giunti, tempi da zero distanziati di almeno 1 ms, velocità iniziale e finale nulle. Interpolazione quintica con accelerazioni, cubica senza. Il controller verifica lo start desiderato `q_d` (tolleranza 0,0001 rad), limiti e singolarità; se rifiuta il piano, ripianificare. La verifica cinematica non equivale a un nuovo controllo collisioni della curva interpolata. Punto-punto e Fly sono opzioni manuali distinte, non riproducono i tempi originali.
- **ROS:** avviare senza override sim, ad esempio `MOVEIT_EXECUTOR=ros USE_FAKE_HARDWARE=true docker compose up --build --no-deps moveit ui`. Inviare `POST /moveit/execute` con `{"plan_id":"…"}`. Solo l'ultimo piano, una volta, senza accettare traiettorie arbitrarie dal client. Risposta sincrona (timeout risultato 120 s); `POST /moveit/cancel` richiede l'annullamento del goal ROS, non del servizio cobot. L'API ROS non usa la coda delle sessioni pylibfranka. Verificare il risultato e lo stato prima di inviare altri comandi.

### Percorso rettilineo (`POST /moveit/plan-cartesian`)

`plan-pose` usa la posa solo come obiettivo per OMPL: il TCP non segue una retta. `plan-cartesian` chiama `compute_cartesian_path` (`moveit_msgs/GetCartesianPath`) e restituisce una traiettoria articolare rettilinea nello spazio cartesiano, valida per `/moveit/execute`, `/moveit/handoff` e `POST /api/motion/execute-timed` come gli altri piani.

Richiesta: `waypoints` (lista di pose `{"position":{x,y,z}, "rpy":[r,p,y] | "orientation":{x,y,z,w}}`, almeno una; una sola = bersaglio) oppure `position` + `rpy`/`orientation` al livello superiore. Opzionali: `group`, `link_name`, `frame_id`, `start_joint_positions` (come `plan-joint`), `speed_factor` (0,1] default 0,2, `max_step` metri tra i punti (0, 0,05] default 0,005, `jump_threshold` salto massimo di un giunto tra due punti in rad default 1,0, `avoid_collisions` default `true`, `min_fraction` (0,1] default 1,0.

Risposta: come gli altri `plan-*` (`success`, `plan_id`, `executor`, `error_code`, `error_name`, `planning_time`, `trajectory`) più `fraction` (0..1 del percorso raggiunto), `max_joint_jump` (rad), `path_length_m` (stima, `null` se la FK di partenza non è disponibile), `warnings` e, se `success` è `false`, `error` leggibile. `error_name` può essere `PATH_INCOMPLETE` (frazione sotto `min_fraction`), `JOINT_JUMP`, `PATH_EMPTY` o il codice MoveIt del servizio; in questi casi `plan_id` è `null`.

Il servizio restituisce un percorso senza tempi: `cartesian_path.py` assegna in Python tempi, velocità e accelerazioni (minimum-jerk sull'ascissa curvilinea, da fermo a fermo, `dt` ≥ 1 ms) rispettando `speed_factor` × 0,75 dei limiti FR3 di `fr3_limits.py`, così da superare il pre-check Cobot (0,8). Nei punti con svolta brusca (>30° nello spazio dei giunti, ad esempio tra waypoint) il moto si ferma. Le posizioni sono quelle di MoveIt; si scartano solo punti consecutivi identici. Limiti: il controller Cobot accetta al massimo 10000 punti e 600 s; `compute_cartesian_path` non riceve il tavolo del simulatore (il piano di lavoro viene segnalato in `warnings`).

### Limiti di accelerazione

Il `moveit.launch.py` upstream non passa nessun `joint_limits.yaml` a `move_group`: MoveIt registra «Joint acceleration limits are not defined» e usa 1 rad/s². `joint_limits.yaml` contiene posizione, velocità e accelerazione dei 7 giunti con gli stessi valori del controller Cobot (`FR3_Q_MIN/MAX`, `FR3_DQ_MAX`, `FR3_DDQ_MAX`, copiati in `fr3_limits.py`). `Dockerfile` esegue `apply_joint_limits.py` prima di `colcon build`: copia il file in `franka_fr3_moveit_config/config` e aggiunge `robot_description_planning` ai parametri di `move_group` (la build fallisce se il launch upstream cambia forma). Vale sia per `entrypoint.sh` sia per la lease dinamica. `sim_adapter.launch.py` imposta già le accelerazioni dal controller del simulatore.

`GET /moveit/status` include `acceleration_limits`: `{"defined": true|false|null, "missing_joints": [...], "message": "…"|null}`, letto dai parametri `robot_description_planning.joint_limits.<giunto>.has_acceleration_limits` e `max_acceleration` di `move_group`. `null` = non ancora leggibile (move_group non avviato, ad esempio con driver lazy); la lettura avviene in background, ritenta ogni 5 s e dopo il primo successo resta in cache, quindi la risposta non attende mai ROS.

### Pronto del driver hardware

Con `USE_FAKE_HARDWARE=false` il primo `/joint_states` arriva da `joint_state_publisher` con tutti i giunti a 0, prima che `joint_state_broadcaster` pubblichi lo stato reale: `POST /moveit/execute` verrebbe rifiutato («start point deviates from current robot state»). La lease considera quindi il driver pronto solo quando `/joint_states` coincide, entro `MOVEIT_DRIVER_JOINT_TOLERANCE` (default 0,05 rad), con il campo opzionale `joint_positions` della risposta di Cobot a `POST /acquire` (lista di 7 radianti in ordine `fr3_joint1..7`). Senza il campo accetta solo uno stato plausibile (non tutto a zero e dentro i limiti FR3).

## Evidenza dei test

I test iniziali hanno evidenziato l'assenza dei moduli `workspace` e `timed`, della politica di esecuzione e del campo `table_bounds`. Comandi dalla radice, con dipendenze di test installate e `COBOT_DIR` impostato:

```sh
python -m pytest -q cobot_sim/tests/test_sim.py moveit_api/tests
PYTHONPATH="$COBOT_DIR/src" python -m pytest -q "$COBOT_DIR/tests/test_timed.py"
```

Eseguire separatamente: i test del controller possono sostituire `pylibfranka` con un mock. `test_sim` verifica contatto, arrivo e rifiuto dello start obsoleto; `test_timed` controlla ordine, continuità e input errati. `test_workspace` controlla geometria, telemetria e token; `test_actions` verifica con action ROS simulate che Plan non esegua nulla e che lo stesso piano non possa essere riutilizzato. Le prove con ROS reale e con il robot richiedono l'ambiente di destinazione.
