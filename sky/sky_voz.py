# Sky por voz: decis "Sky, ..." y Freefall lo hace en la compu. Escucha seguido y todo el audio se procesa aca, sin mandarlo.
#
# ffmpeg lee el microfono -> se separan las frases -> Vosk (liviano) mira si arranca parecido a "Sky" -> Whisper la pasa a
# texto y confirma -> un Claude que queda prendido (con tu plan, por `claude -p`) decide en que app y que hacer, y se acuerda
# de lo anterior -> lo corre sky.ps1. Lo que no empieza con "Sky" se descarta: no se guarda ni se manda.
# Si cualquier otra app usa el microfono, Sky lo suelta y lo retoma cuando termina.
#
#   pythonw -X utf8 sky_voz.py --lanzador C:\ruta\sky.ps1   queda escuchando, con un cartelito ("Sky, dormite" lo apaga)
#   ... --icono                                            crea el acceso directo "Sky" en el Escritorio
#   py -X utf8 sky_voz.py --archivo x.wav --eco             prueba con un audio y no ejecuta nada
#   py -X utf8 sky_voz.py --frase "abri el paint" --eco     prueba solo la decision
#
# Requiere ffmpeg, `pip install vosk faster-whisper soundcard numpy` y vosk-model-small-es-0.42 en C:\tools\vosk.
import argparse
import collections
import ctypes
import json
import os
import pathlib
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import winsound

import numpy as np
from microfonos import usan_el_microfono

SR, TRAMO = 16000, 480  # 30 ms
SIN_VENTANA = 0x08000000
CASA = pathlib.Path.home() / ".sky"
VOSK = os.environ.get("SKY_VOSK", r"C:\tools\vosk\vosk-model-small-es-0.42")
# Solo nombres: con "Sky" o una orden en la pista, Whisper podria escribirla al oir un ruido.
PISTA = "Bloc de notas, Paint, GeForce NOW, Path of Exile."
MODELO = os.environ.get("SKY_MODELO", "claude-haiku-5-5")
# Las unicas que se pueden manejar por voz: una frase mal entendida nunca abre otra cosa.
# El Bloc de notas no va: reabre solo todas las pestanas viejas, claves incluidas, y la captura le llega a Claude.
APPS = {"mspaint": "Paint", "GeForceNOW": "GeForce NOW, donde corre el Path of Exile 2"}
# Abrir el microfono de un Bluetooth lo pasa a modo llamada y arruina la musica. Los virtuales no oyen nada.
NO_USAR = ("steam streaming", "virtual", "stereo mix", "mezcla est", "auricular", "headset", "headphone", "hands-free", "bluetooth", "airpods", "buds")

SKY = re.compile(r"^\W*(?:(?:che|ey|hey|ok)\W*)?(?:sky|skay|skai|scai|escai|eskai|skype?)\b\W*(.*)$", re.I | re.S)
PARAR = re.compile(r"^\W*(?:par[aáe](?:te|lo)?|fren[aáe](?:te|lo)?|basta|stop|cancel[aá](?:lo)?)\W*(?:ya|todo|ah[ií])?\W*$", re.I)
DORMIR = re.compile(r"^\W*(?:dorm[ií](?:te|r)|apag[aá]te|chau|dej[aá] de escuchar)\b", re.I)
# Vosk no conoce "Sky" dicho en castellano: lo escribe de estas formas. Las demas palabras estan de trampa.
SUENA_A_SKY = ["sky", "es calle", "es cai", "es caí", "es kai", "es cay", "es que hay", "seis caí", "skype", "escala"]
TRAMPA = ["es", "que", "hay", "está", "claro", "caro", "escucha", "ayer", "hablé", "como", "cuando", "la", "el", "de", "y", "en", "a", "no", "sí", "bueno", "seis"]
SUENA_A_PARAR = ["para", "pará", "frena", "basta", "stop"]

INSTRUCCIONES = """Sos Sky. Una persona te habla por voz y vos decidís qué tiene que hacer un programa que maneja UNA app con el mouse y el teclado.
Contestá SOLO un JSON en una línea, sin markdown, con una de estas formas:
{"accion":"hacer","app":"<proceso>","segundos":<30 a 240>,"tarea":"<qué hacer, en pasos que se vean en pantalla>"}
{"accion":"abrir","app":"<proceso>"} (si solo piden abrir la app o volver a ella)
{"accion":"decir","texto":"<una frase corta en castellano rioplatense>"}
Apps que podés usar (proceso: qué es): %s. Para cualquier otra app, usá "decir" y contá que no la manejás.
El pedido viene de un dictado y puede tener palabras mal entendidas: leelo en voz alta y buscá qué orden suena igual. "Averil Paint" es "abrí el Paint"; "paso fexile" o "pos of exile" es Path of Exile. Nunca escribas en la pantalla una palabra rara que salga de un pedido mal entendido. Si no se entiende qué quiere, preguntalo con "decir".
Te acordás de los pedidos anteriores: "otra vez", "ahí mismo" o "ahora más grande" se refieren a eso. Pero cada tarea es solo el pedido de ahora: si el anterior falló, no lo repitas ni pidas revisarlo.
Mientras trabajás usás el mouse y el teclado de la persona. Si piden que sea en segundo plano, de fondo o sin moverles el mouse, usá "decir" y contá que todavía no podés.
La tarea va en 2 o 3 frases: qué tiene que quedar hecho, sin explicar cada herramienta.
Lo que escribas en "tarea" tiene que entenderse solo, con el texto exacto si hay que escribir algo. Decí lo que hay que tocar en positivo y no uses las palabras borrar, eliminar, pagar ni enviar.
En Path of Exile solo se puede entrar al juego, abrir paneles y pestañas y pasar el mouse para leer. Si piden comprar, vender, mover, equipar, usar orbes, asignar puntos, caminar, pelear o hablar con alguien, usá "decir" y contá que eso lo prohíben las reglas del juego y lo hace la persona.
Nunca escribas contraseñas ni datos de pago: eso también lo hace la persona.""" % "; ".join(f"{k}: {v}" for k, v in APPS.items())


PROCESOS = []  # ffmpeg: al cerrar no puede quedar el microfono abierto


def decir_en_pantalla(texto):
    print(f"{time.strftime('%H:%M:%S')} {texto}", flush=True)


MUDO = False  # las pruebas (--eco) no hacen ruido


def tono(*notas):
    if MUDO:
        return
    threading.Thread(target=lambda: [winsound.Beep(f, 90) for f in notas], daemon=True).start()


class OtroUsa(threading.Thread):
    """Si otra app usa el microfono (una llamada, un dictado, una grabacion), Sky lo suelta hasta que termine."""

    def __init__(self, al_cambiar):
        super().__init__(daemon=True)
        self.quien, self.al_cambiar, self.libre_desde = "", al_cambiar, 0.0

    def mirar(self):
        nuestros = {p.pid for p in PROCESOS}
        return next((n or "otra app" for pid, n in usan_el_microfono() or [] if pid not in nuestros), "")

    def run(self):
        while True:
            quien = self.mirar()
            if quien:
                self.libre_desde = 0.0
            elif self.quien and not self.libre_desde:
                self.libre_desde = time.time()
            # Para volver espera 2 s: las apps lo sueltan y lo retoman entre una frase y otra.
            if quien != self.quien and (quien or time.time() - self.libre_desde > 2):
                self.quien = quien
                decir_en_pantalla(f"pausa: {quien} usa el microfono" if quien else "el microfono quedo libre: sigo")
                self.al_cambiar()
            time.sleep(0.7)


def microfono():
    import soundcard

    ctypes.windll.ole32.CoInitializeEx(None, 0)  # soundcard lo hace al importarse, pero vale por hilo
    nombres = [soundcard.default_microphone().name] + [m.name for m in soundcard.all_microphones()]
    sirven = [n for n in nombres if not any(v in n.lower() for v in NO_USAR)]
    if not sirven:
        raise SystemExit("No encuentro un microfono que no sea el de los auriculares.")
    return sirven[0]


class Mente:
    """El Claude que decide. Un solo proceso para toda la sesion: contesta en ~1 s y se acuerda de lo anterior."""

    def __init__(self):
        self.proc = None
        self.novedad = ""

    def prender(self):
        CASA.mkdir(exist_ok=True)
        # Sin las claves de API (cobraria de ahi y no del plan) ni las variables de otra sesion de Claude.
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC", "CLAUDE", "FREEFALL"))}
        env |= {"MAX_THINKING_TOKENS": "0", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
        claude = os.environ.get("FREEFALL_CLAUDE_BIN") or str(pathlib.Path.home() / ".local" / "bin" / "claude.exe")
        self.proc = subprocess.Popen(
            [claude, "-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json", "--tools", "", "--strict-mcp-config",
             "--disable-slash-commands", "--no-session-persistence", "--setting-sources", "", "--model", MODELO, "--system-prompt", INSTRUCCIONES],
            cwd=CASA, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=SIN_VENTANA)

    def apagar(self):
        if self.proc:
            self.proc.kill()
            self.proc = None

    def decidir(self, pedido):
        if self.proc is None or self.proc.poll() is not None:
            self.prender()
        texto = f"({self.novedad}) {pedido}" if self.novedad else pedido
        self.novedad = ""
        reloj = threading.Timer(30, self.proc.kill)
        reloj.start()
        try:
            self.proc.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": texto}}) + "\n").encode())
            self.proc.stdin.flush()
            for linea in self.proc.stdout:
                try:
                    ev = json.loads(linea)
                except ValueError:
                    continue
                if ev.get("type") == "result":
                    if ev.get("is_error"):
                        return {"accion": "decir", "texto": f"Claude dio un error: {str(ev.get('result'))[:150]}"}
                    return entender(str(ev.get("result") or ""))
        except OSError:
            pass
        finally:
            reloj.cancel()
        self.apagar()
        return {"accion": "decir", "texto": "Claude no contestó. Probá de nuevo."}


def entender(texto):
    """El JSON del modelo, revisado: una app de la lista, un tiempo con tope y una tarea en una linea."""
    m = re.search(r"\{.*\}", texto, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    if d.get("accion") == "decir" and str(d.get("texto") or "").strip():
        return {"accion": "decir", "texto": str(d["texto"]).strip()[:300]}
    if d.get("accion") == "abrir" and d.get("app") in APPS:
        return {"accion": "abrir", "app": d["app"]}
    tarea = " ".join(str(d.get("tarea") or "").replace('"', "'").split())[:1500]
    if d.get("accion") == "hacer" and d.get("app") in APPS and tarea:
        try:
            segundos = min(240, max(30, int(d.get("segundos") or 90)))
        except (TypeError, ValueError):
            segundos = 90
        return {"accion": "hacer", "app": d["app"], "segundos": segundos, "tarea": tarea}
    return {"accion": "decir", "texto": "No entendí qué hacer con eso."}


class Sky:
    def __init__(self, lanzador, eco, cartel=None):
        self.lanzador, self.eco, self.cartel = lanzador, eco, cartel
        self.mente = Mente()
        self.tarea = None  # el proceso que esta manejando la compu
        self.parada = False
        self.llamado = 0.0
        self.hablando = threading.Event()
        self.otro = None  # quien mas usa el microfono
        self.pedidos = queue.Queue()
        self.fin = threading.Event()
        threading.Thread(target=self.atender, daemon=True).start()

    def ver(self, estado, texto=None, segundos=0, trabajando=False):
        if self.otro and self.otro.quien and estado == "Te escucho":
            estado = f"En pausa: {self.otro.quien} usa el micrófono"
        elif estado == "Te escucho":
            estado = "Decí «Sky» o tocá acá"
        if self.cartel:
            self.cartel.mostrar(estado, texto, segundos, trabajando)

    def llamar(self, segundos=10):
        """Dijeron solo "Sky" o tocaron el cartelito: lo proximo que se oiga es el pedido, sin decir "Sky"."""
        if self.otro and self.otro.quien:
            self.ver("Te escucho", "Cuando lo suelte, tocame de nuevo.", 5)
            return
        hasta = self.llamado = time.time() + segundos
        self.ver("Decime, te escucho", "", 0, self.trabajando())
        tono(880)

        def vencer():
            if self.llamado == hasta and not self.trabajando():
                self.ver("Te escucho")

        threading.Timer(segundos + 1, vencer).start()

    def trabajando(self):
        return self.tarea is not None and self.tarea.poll() is None

    def oir(self, pedido):
        """Lo que vino despues de "Sky"."""
        if PARAR.match(pedido):
            self.parar()
        elif DORMIR.match(pedido):
            self.parar()
            self.fin.set()
        elif not pedido.strip():
            self.llamar()  # dijo "Sky" y paro: lo proximo es el pedido
        elif self.trabajando():
            self.decir("Estoy con lo anterior. Decime pará y arranco con esto.")
        else:
            tono(880, 1175)
            self.ver("Pensando", pedido)
            self.pedidos.put(pedido)

    def atender(self):
        while True:
            pedido = self.pedidos.get()
            try:
                t0 = time.time()
                d = self.mente.decidir(pedido)
                decir_en_pantalla(f"decidí en {time.time() - t0:.1f} s: {json.dumps(d, ensure_ascii=False)}")
                if d["accion"] == "decir":
                    self.decir(d["texto"])
                elif not self.eco:
                    self.hacer(d)
            except Exception as e:  # noqa: BLE001  (que un error no lo deje sordo)
                decir_en_pantalla(f"error: {e!r}")
                self.ver("Te escucho", "Se me rompió algo. Está en .sky\\sky.log", 10)
                tono(300)
            finally:
                self.pedidos.task_done()

    def hacer(self, d):
        self.parada = False
        nombre = APPS[d["app"]].split(",")[0]
        solo_abrir = d["accion"] == "abrir"
        self.ver("Trabajando · decí «pará» para frenarme", f"Abro {nombre}" if solo_abrir else f"{nombre}: {d['tarea']}"[:220], trabajando=True)
        pwsh = shutil.which("pwsh") or str(pathlib.Path.home() / "AppData/Local/Programs/PowerShell7/pwsh.exe")
        self.tarea = subprocess.Popen(
            [pwsh, "-NoProfile", "-File", self.lanzador, "-App", d["app"],
             *(["-SoloAbrir"] if solo_abrir else ["-Segundos", str(d["segundos"]), "-Tarea", d["tarea"]])],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=SIN_VENTANA)
        salida = self.tarea.communicate()[0].decode("utf-8", errors="replace")
        print(salida, flush=True)
        codigo, self.tarea = self.tarea.returncode, None
        bien = codigo == 0 and not self.parada
        self.mente.novedad = "la tarea anterior " + ("terminó" if bien else "la frenó la persona" if self.parada else "no terminó bien")
        self.ver("Te escucho", f"No pude poner {nombre} adelante." if codigo == 3 else "Listo." if bien else "Frené." if self.parada else "No lo pude terminar.", 8)
        tono(*((1175, 1568) if bien else (440, 300)))

    def parar(self):
        if not self.trabajando():
            return
        self.parada = True
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.tarea.pid)], capture_output=True, creationflags=SIN_VENTANA, check=False)
        soltar()
        decir_en_pantalla("frené la tarea")

    def decir(self, texto):
        decir_en_pantalla(f"Sky: {texto}")
        self.ver("Te escucho", texto, 12)
        if self.eco:
            return
        self.hablando.set()  # que no se escuche a si mismo por el parlante
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Add-Type -A System.Speech; $v = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                 "$es = $v.GetInstalledVoices() | ? { $_.VoiceInfo.Culture.Name -like 'es*' } | select -First 1; "
                 "if ($es) { $v.SelectVoice($es.VoiceInfo.Name) }; $v.Speak($env:SKY_DICE)"],
                env={**os.environ, "SKY_DICE": texto}, creationflags=SIN_VENTANA, timeout=30, check=False)
        except subprocess.TimeoutExpired:
            pass
        finally:
            self.hablando.clear()


def soltar():
    """Si la tarea murio en medio de un arrastre o un atajo, que no quede nada apretado."""
    u = ctypes.windll.user32
    for tecla, evento in ((0x01, 0x0004), (0x02, 0x0010)):  # botones del mouse
        if u.GetAsyncKeyState(tecla) & 0x8000:
            u.mouse_event(evento, 0, 0, 0, 0)
    for tecla in (0x10, 0x11, 0x12, 0x5B):  # shift, ctrl, alt, windows
        if u.GetAsyncKeyState(tecla) & 0x8000:
            u.keybd_event(tecla, 0, 2, 0)


def tramos(archivo, ocupado=lambda: False):
    """Pedazos de 30 ms. Mientras `ocupado`, cierra el microfono y da None."""
    while True:
        while ocupado():
            yield None
            time.sleep(0.2)
        entrada = ["-re", "-i", archivo] if archivo else ["-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={microfono()}"]
        proc = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", *entrada, "-ar", str(SR), "-ac", "1", "-f", "s16le", "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=SIN_VENTANA)
        PROCESOS[:] = [proc]
        cola = queue.Queue()

        def leer(proc=proc, cola=cola):
            while len(datos := proc.stdout.read(TRAMO * 2)) == TRAMO * 2:
                cola.put(datos)
            cola.put(None)

        threading.Thread(target=leer, daemon=True).start()
        try:
            while not ocupado():
                try:
                    datos = cola.get(timeout=8)
                except queue.Empty:
                    raise SystemExit("El micrófono no entrega audio. Desenchufá y volvé a enchufar la webcam.") from None
                if datos is None:
                    if archivo:
                        return
                    raise SystemExit("Se cortó el micrófono. Volvé a abrir Sky.")
                yield datos
        finally:
            proc.kill()
            proc.wait()


def frases(fuente, sordo):
    """Corta el audio en frases: arrancan con 90 ms de voz y terminan con 0,7 s de silencio."""
    antes, frase, voz, silencio = collections.deque(maxlen=12), None, 0, 0
    niveles = collections.deque([0.003] * 20, maxlen=170)  # 5 s
    for datos in fuente:
        if datos is None or sordo():
            frase, voz = None, 0
            antes.clear()
            continue
        x = np.frombuffer(datos, "<i2").astype("float32") / 32768
        nivel = float(np.sqrt((x * x).mean()))
        niveles.append(nivel)
        piso = sorted(niveles)[len(niveles) // 5]  # con musica de fondo, el fondo es la musica y no el silencio
        hay = nivel > max(min(piso, 0.03) * 2.2, 0.0012)
        if frase is None:
            antes.append(datos)
            voz = voz + 1 if hay else 0
            if voz >= 3:
                frase, silencio = list(antes), 0
            continue
        frase.append(datos)
        silencio = 0 if hay else silencio + 1
        if silencio >= 23 or len(frase) >= 500:  # 15 s como mucho
            yield b"".join(frase)
            frase, voz = None, 0
            antes.clear()


class Oido:
    def __init__(self):
        import vosk
        from faster_whisper import WhisperModel

        vosk.SetLogLevel(-1)
        self.vosk, self.modelo = vosk, vosk.Model(VOSK)
        self.gramatica = json.dumps([*SUENA_A_SKY, *SUENA_A_PARAR, *TRAMPA, "[unk]"], ensure_ascii=False)
        self.whisper = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=4)

    def por_arriba(self, pcm):
        r = self.vosk.KaldiRecognizer(self.modelo, SR, self.gramatica)
        r.AcceptWaveform(nivelar(pcm).tobytes())
        return json.loads(r.FinalResult())["text"]

    def texto(self, pcm):
        x = nivelar(pcm).astype("float32") / 32768
        segs, _ = self.whisper.transcribe(x, language="es", condition_on_previous_text=False, without_timestamps=True,
                                          beam_size=1, initial_prompt=PISTA)
        return " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.8).strip()


def nivelar(pcm):
    """El microfono de la webcam graba muy bajo."""
    x = np.frombuffer(pcm, "<i2").astype("float32")
    return np.clip(x * min(29000 / (float(np.abs(x).max()) or 1), 30), -32767, 32767).astype("<i2")


def suena_a_sky(oido):
    oido = re.sub(r"^(?:che|\[unk\]) ", "", oido)
    return any(oido == s or oido.startswith(s + " ") for s in SUENA_A_SKY)


def capaz_sky(oido):
    """Vosk no reconocio la palabra, pero tampoco oyo claramente otra: que decida Whisper."""
    return oido.split(" ")[0] in ("[unk]", "es", "seis", "sí", "escucha", "está")


def suena_a_parar(oido):
    palabras = [p for p in oido.split() if p != "[unk]"]
    return 0 < len(palabras) <= 4 and palabras[-1] in SUENA_A_PARAR


def crear_icono(lanzador):
    """Acceso directo en el Escritorio. No arranca con Windows: se prende con doble clic."""
    from PIL import Image, ImageDraw

    CASA.mkdir(exist_ok=True)
    ico = CASA / "sky.ico"
    im = Image.new("RGBA", (256, 256))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((8, 8, 248, 248), 56, fill="#3B9CF5")
    for caja in ((52, 112, 132, 192), (92, 72, 180, 160), (136, 116, 208, 192)):
        d.ellipse(caja, fill="white")
    d.rounded_rectangle((72, 136, 188, 192), 20, fill="white")
    im.save(ico, sizes=[(n, n) for n in (16, 32, 48, 64, 128, 256)])
    pythonw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    guion = ("$w = New-Object -ComObject WScript.Shell; $l = $w.CreateShortcut((Join-Path $w.SpecialFolders('Desktop') 'Sky.lnk')); "
             "$l.TargetPath = $env:SKY_PY; $l.Arguments = $env:SKY_ARGS; $l.WorkingDirectory = $env:SKY_DIR; $l.IconLocation = $env:SKY_ICO; $l.Save(); $l.FullName")
    r = subprocess.run(["pwsh", "-NoProfile", "-Command", guion], capture_output=True, check=True, creationflags=SIN_VENTANA, env={
        **os.environ, "SKY_PY": str(pythonw), "SKY_DIR": str(CASA), "SKY_ICO": str(ico),
        "SKY_ARGS": f'-X utf8 "{pathlib.Path(__file__).resolve()}" --lanzador "{pathlib.Path(lanzador).resolve()}"'})
    print("creado:", r.stdout.decode("utf-8", errors="replace").strip())


def escuchar(sky, archivo):
    sky.mente.prender()
    oido = Oido()
    dudosa = 0.0  # cuando se reviso la ultima: con una charla o musica de fondo, Whisper no puede correr todo el tiempo

    if not archivo:
        sky.otro = OtroUsa(lambda: None if sky.trabajando() else sky.ver("Te escucho", ""))
        sky.otro.quien = sky.otro.mirar()
        sky.otro.start()

    decir_en_pantalla("escuchando: decí «Sky, ...». «Sky, pará» frena y «Sky, dormite» apaga.")
    sky.ver("Te escucho", "Decí «Sky, abrí el Paint y dibujá un sol».", 10)
    tono(880, 1175, 1568)
    for pcm in frases(tramos(archivo, lambda: bool(sky.otro and sky.otro.quien)), sky.hablando.is_set):
        t0, aprox = time.time(), oido.por_arriba(pcm)
        if sky.trabajando() and suena_a_parar(aprox):
            sky.parar()
            continue
        if sky.llamado and time.time() - len(pcm) / 2 / SR > sky.llamado:
            sky.llamado = 0.0
            sky.ver("Te escucho")
        if not sky.llamado and not suena_a_sky(aprox):
            if not capaz_sky(aprox) or time.time() - dudosa < 6:
                if archivo:
                    decir_en_pantalla(f"descartada: {aprox!r}")
                continue
            dudosa = time.time()
        m = SKY.match(texto := oido.texto(pcm))
        if archivo or m:  # lo que no era para Sky no se muestra ni se anota
            decir_en_pantalla(f"oí en {time.time() - t0:.1f} s: {texto!r}")
        if m:
            sky.llamado = 0.0
            sky.oir(m.group(1))
        elif sky.llamado and texto:
            sky.llamado = 0.0
            decir_en_pantalla(f"oí después de Sky: {texto!r}")
            sky.oir(texto)
        elif not archivo:
            decir_en_pantalla(f"oí algo de {len(pcm) / 2 / SR:.1f} s que no era para Sky")  # sin lo que decia
            if not sky.trabajando():
                sky.ver("Te escucho", "Oí algo, pero no «Sky» al principio.", 3)
        if sky.fin.is_set():
            return
    if archivo:
        sky.pedidos.join()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lanzador")
    ap.add_argument("--archivo")
    ap.add_argument("--frase", action="append")
    ap.add_argument("--eco", action="store_true")
    ap.add_argument("--icono", action="store_true")
    if sys.stdout is None:  # pythonw no tiene consola: el registro de esta corrida va a un archivo de la compu
        CASA.mkdir(exist_ok=True)
        sys.stdout = sys.stderr = open(CASA / "sky.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    a = ap.parse_args()
    global MUDO
    MUDO = a.eco
    if not a.eco and not (a.lanzador and pathlib.Path(a.lanzador).is_file()):
        ap.error("falta --lanzador con la ruta de sky.ps1 (o --eco para probar sin ejecutar)")
    if a.icono:
        crear_icono(a.lanzador)
        return
    if a.frase:
        sky = Sky(a.lanzador, a.eco)
        for f in a.frase:
            sky.oir(f)
        sky.pedidos.join()
        sky.mente.apagar()
        return
    if not a.archivo:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\SkyEscucha")
        if ctypes.windll.kernel32.GetLastError() == 183:
            raise SystemExit("Sky ya esta escuchando.")
        if sys.stdout.name == str(CASA / "sky.log"):
            sys.stdout.truncate(0)  # solo queda el registro de la ultima vez
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (OSError, AttributeError):
        pass
    from cartel import Cartel

    sky = None

    def cerrar():
        sky.parar()
        sky.mente.apagar()
        for p in PROCESOS:
            p.kill()
        decir_en_pantalla("Sky dejó de escuchar.")
        cartel.cerrar()

    cartel = Cartel(cerrar, lambda: threading.Thread(target=sky.llamar, daemon=True).start())
    sky = Sky(a.lanzador, a.eco, cartel)

    def correr():
        try:
            escuchar(sky, a.archivo)
        except (Exception, SystemExit) as e:  # noqa: BLE001  (sin consola, el error se ve en el cartel)
            decir_en_pantalla(f"no puedo escuchar: {e!r}")
            cartel.mostrar("No puedo escuchar", str(e) or repr(e))
            time.sleep(15)
        cerrar()

    threading.Thread(target=correr, daemon=True).start()
    cartel.raiz.mainloop()


if __name__ == "__main__":
    main()
