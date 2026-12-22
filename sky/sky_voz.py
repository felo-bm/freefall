# Sky por voz: decis "Sky, ..." y Freefall lo hace en la compu. Escucha seguido y todo el audio se procesa aca, sin mandarlo.
#
# ffmpeg lee el microfono -> se separan las frases -> Vosk (liviano) mira si arranca parecido a "Sky" -> Whisper la pasa a
# texto y confirma -> un Claude que queda prendido (con tu plan, por `claude -p`) decide en que app y que hacer, y se acuerda
# de lo anterior -> lo corre sky.ps1. Lo que no empieza con "Sky" se descarta: no se guarda ni se manda.
# Se calla mientras la app de Claude usa el microfono (dictando en el chat).
#
#   py -X utf8 sky_voz.py --lanzador C:\ruta\sky.ps1        queda escuchando ("Sky, dormite" lo apaga)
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
import subprocess
import threading
import time
import winsound

import numpy as np

SR, TRAMO = 16000, 480  # 30 ms
SIN_VENTANA = 0x08000000
CASA = pathlib.Path.home() / ".sky"
VOSK = os.environ.get("SKY_VOSK", r"C:\tools\vosk\vosk-model-small-es-0.42")
# Solo nombres: con "Sky" o una orden en la pista, Whisper podria escribirla al oir un ruido.
PISTA = "Bloc de notas, Paint, GeForce NOW, Path of Exile."
MODELO = os.environ.get("SKY_MODELO", "claude-haiku-5-5")
# Las unicas que se pueden manejar por voz: una frase mal entendida nunca abre otra cosa.
APPS = {"notepad": "Bloc de notas", "mspaint": "Paint", "GeForceNOW": "GeForce NOW, donde corre el Path of Exile 2"}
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
{"accion":"decir","texto":"<una frase corta en castellano rioplatense>"}
Apps que podés usar (proceso: qué es): %s. Para cualquier otra app, usá "decir" y contá que no la manejás.
El pedido viene de un dictado y puede tener palabras mal entendidas: "paso fexile" o "pos of exile" es Path of Exile. Si no se entiende qué quiere, preguntalo con "decir".
Te acordás de los pedidos anteriores: "otra vez", "ahí mismo" o "ahora más grande" se refieren a eso.
Lo que escribas en "tarea" tiene que entenderse solo, con el texto exacto si hay que escribir algo. Decí lo que hay que tocar en positivo y no uses las palabras borrar, eliminar, pagar ni enviar.
En Path of Exile solo se puede entrar al juego, abrir paneles y pestañas y pasar el mouse para leer. Si piden comprar, vender, mover, equipar, usar orbes, asignar puntos, caminar, pelear o hablar con alguien, usá "decir" y contá que eso lo prohíben las reglas del juego y lo hace la persona.
Nunca escribas contraseñas ni datos de pago: eso también lo hace la persona.""" % "; ".join(f"{k}: {v}" for k, v in APPS.items())


def decir_en_pantalla(texto):
    print(f"{time.strftime('%H:%M:%S')} {texto}", flush=True)


MUDO = False  # las pruebas (--eco) no hacen ruido


def tono(*notas):
    if MUDO:
        return
    threading.Thread(target=lambda: [winsound.Beep(f, 90) for f in notas], daemon=True).start()


def apps_con_microfono():
    """Las apps que tienen el microfono abierto ahora (Windows deja LastUsedTimeStop en 0 mientras lo usan)."""
    import winreg

    usando = []

    def recorrer(ruta):
        try:
            clave = winreg.OpenKey(winreg.HKEY_CURRENT_USER, ruta)
        except OSError:
            return
        with clave:
            for i in range(winreg.QueryInfoKey(clave)[0]):
                sub = winreg.EnumKey(clave, i)
                if sub == "NonPackaged":
                    recorrer(ruta + "\\" + sub)
                    continue
                try:
                    with winreg.OpenKey(clave, sub) as s:
                        if winreg.QueryValueEx(s, "LastUsedTimeStart")[0] and not winreg.QueryValueEx(s, "LastUsedTimeStop")[0]:
                            usando.append(sub)
                except OSError:
                    continue

    recorrer(r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone")
    return usando


def claude_tiene_el_mic():
    return any(re.split(r"[\\/#]", a)[-1].lower().startswith("claude") for a in apps_con_microfono())


def microfono():
    import soundcard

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
    tarea = " ".join(str(d.get("tarea") or "").replace('"', "'").split())[:1500]
    if d.get("accion") == "hacer" and d.get("app") in APPS and tarea:
        try:
            segundos = min(240, max(30, int(d.get("segundos") or 90)))
        except (TypeError, ValueError):
            segundos = 90
        return {"accion": "hacer", "app": d["app"], "segundos": segundos, "tarea": tarea}
    return {"accion": "decir", "texto": "No entendí qué hacer con eso."}


class Sky:
    def __init__(self, lanzador, eco):
        self.lanzador, self.eco = lanzador, eco
        self.mente = Mente()
        self.tarea = None  # el proceso que esta manejando la compu
        self.parada = False
        self.hablando = threading.Event()
        self.pedidos = queue.Queue()
        self.fin = threading.Event()
        threading.Thread(target=self.atender, daemon=True).start()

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
            tono(880)
        elif self.trabajando():
            self.decir("Estoy con lo anterior. Decime pará y arranco con esto.")
        else:
            tono(880, 1175)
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
                tono(300)
            finally:
                self.pedidos.task_done()

    def hacer(self, d):
        self.parada = False
        self.tarea = subprocess.Popen(
            ["pwsh", "-NoProfile", "-File", self.lanzador, "-App", d["app"], "-Segundos", str(d["segundos"]), "-Tarea", d["tarea"]],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=SIN_VENTANA)
        salida = self.tarea.communicate()[0].decode("utf-8", errors="replace")
        print(salida, flush=True)
        codigo, self.tarea = self.tarea.returncode, None
        bien = codigo == 0 and not self.parada
        self.mente.novedad = "la tarea anterior " + ("terminó" if bien else "la frenó la persona" if self.parada else "no terminó bien")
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


def tramos(archivo):
    entrada = ["-re", "-i", archivo] if archivo else ["-f", "dshow", "-audio_buffer_size", "50", "-i", f"audio={microfono()}"]
    proc = subprocess.Popen(["ffmpeg", "-v", "error", "-nostdin", *entrada, "-ar", str(SR), "-ac", "1", "-f", "s16le", "-"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=SIN_VENTANA)
    cola = queue.Queue()

    def leer():
        while len(datos := proc.stdout.read(TRAMO * 2)) == TRAMO * 2:
            cola.put(datos)
        cola.put(None)

    threading.Thread(target=leer, daemon=True).start()
    try:
        while True:
            try:
                datos = cola.get(timeout=8)
            except queue.Empty:
                raise SystemExit("El microfono no entrega audio. Desenchufa y volve a enchufar la webcam.") from None
            if datos is None:
                return
            yield datos
    finally:
        proc.kill()


def frases(fuente, sordo):
    """Corta el audio en frases: arrancan con 90 ms de voz y terminan con 0,7 s de silencio."""
    piso, antes, frase, voz, silencio = 0.003, collections.deque(maxlen=12), None, 0, 0
    for datos in fuente:
        if sordo():
            frase, voz = None, 0
            antes.clear()
            continue
        x = np.frombuffer(datos, "<i2").astype("float32") / 32768
        nivel = float(np.sqrt((x * x).mean()))
        hay = nivel > max(piso * 2.5, 0.0012)
        if not hay:
            piso = piso * 0.995 + nivel * 0.005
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


def suena_a_parar(oido):
    palabras = [p for p in oido.split() if p != "[unk]"]
    return 0 < len(palabras) <= 4 and palabras[-1] in SUENA_A_PARAR


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lanzador")
    ap.add_argument("--archivo")
    ap.add_argument("--frase", action="append")
    ap.add_argument("--eco", action="store_true")
    a = ap.parse_args()
    global MUDO
    MUDO = a.eco
    if not a.eco and not (a.lanzador and pathlib.Path(a.lanzador).is_file()):
        ap.error("falta --lanzador con la ruta de sky.ps1 (o --eco para probar sin ejecutar)")
    if not a.archivo and not a.frase:
        ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\SkyEscucha")
        if ctypes.windll.kernel32.GetLastError() == 183:
            raise SystemExit("Sky ya esta escuchando.")
    sky = Sky(a.lanzador, a.eco)
    if a.frase:
        for f in a.frase:
            sky.oir(f)
        sky.pedidos.join()
        sky.mente.apagar()
        return
    oido = Oido()
    sky.mente.prender()
    dictando = {"si": False, "hasta": 0.0}

    def sordo():
        if a.archivo:
            return False
        if time.time() > dictando["hasta"]:
            dictando.update(si=claude_tiene_el_mic(), hasta=time.time() + 1)
        return dictando["si"] or sky.hablando.is_set()

    decir_en_pantalla("escuchando: decí «Sky, ...». «Sky, pará» frena y «Sky, dormite» apaga.")
    tono(880, 1175, 1568)
    try:
        for pcm in frases(tramos(a.archivo), sordo):
            t0, aprox = time.time(), oido.por_arriba(pcm)
            if sky.trabajando() and suena_a_parar(aprox):
                sky.parar()
                continue
            if not suena_a_sky(aprox):
                if a.archivo:
                    decir_en_pantalla(f"descartada: {aprox!r}")
                continue
            m = SKY.match(texto := oido.texto(pcm))
            if a.archivo or m:  # lo que no era para Sky no se muestra
                decir_en_pantalla(f"oí en {time.time() - t0:.1f} s: {texto!r}")
            if m:
                sky.oir(m.group(1))
            if sky.fin.is_set():
                break
        if a.archivo:
            sky.pedidos.join()
    except KeyboardInterrupt:
        pass
    finally:
        sky.parar()
        sky.mente.apagar()
        decir_en_pantalla("Sky dejó de escuchar.")


if __name__ == "__main__":
    main()
