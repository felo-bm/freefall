# El cartelito de Sky: abajo a la derecha, siempre a la vista mientras el microfono esta abierto. Es un boton:
# un clic y escucha sin que haya que decir "Sky". Arrastrandolo se mueve, y recuerda el lugar. La cruz lo apaga.
# Solo lo toca el hilo principal; los otros piden por `mostrar`.
import ctypes
import json
import pathlib
import queue
import tkinter as tk

FONDO, ENCIMA, CELESTE, LETRA, TENUE = "#0B1220", "#17263F", "#6CB8FF", "#EEF4FB", "#8494A8"
FUENTE = "Segoe UI Variable Text"
NO_ACTIVA, HERRAMIENTA, ATRAVESABLE = 0x08000000, 0x80, 0x20

LUGAR = pathlib.Path.home() / ".sky" / "cartel.json"  # la esquina de abajo a la derecha


class Cartel:
    def __init__(self, al_cerrar, al_tocar):
        self.pedidos = queue.Queue()
        self.al_tocar = al_tocar
        self.agarrado, self.movido = (0, 0), False
        try:
            self.esquina = tuple(int(n) for n in json.loads(LUGAR.read_text()))[:2]
        except (OSError, ValueError, TypeError):
            self.esquina = None
        self.vuelve = None  # el turno en que un mensaje se borra y queda solo el estado
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        antes = u.GetForegroundWindow()
        self.raiz = tk.Tk()
        self.raiz.withdraw()
        self.raiz.title("Sky")
        self.raiz.overrideredirect(True)
        self.raiz.attributes("-topmost", True, "-alpha", 0.94)
        self.raiz.configure(bg=FONDO)
        self.k = k = self.raiz.winfo_fpixels("1i") / 96
        marco = tk.Frame(self.raiz, bg=FONDO, padx=int(14 * k), pady=int(8 * k))
        marco.pack()
        arriba = tk.Frame(marco, bg=FONDO)
        arriba.pack(fill="x")
        tk.Label(arriba, text="SKY", bg=FONDO, fg=CELESTE, font=(FUENTE, 9, "bold")).pack(side="left")
        cruz = tk.Label(arriba, text="✕", bg=FONDO, fg=TENUE, font=(FUENTE, 9), cursor="hand2")
        cruz.pack(side="right", padx=(int(12 * k), 0))
        cruz.bind("<Button-1>", lambda _: al_cerrar())
        self.estado = tk.Label(arriba, text="Preparándome…", bg=FONDO, fg=TENUE, font=(FUENTE, 9))
        self.estado.pack(side="left", padx=(int(8 * k), 0))
        self.cuerpo = tk.Label(marco, bg=FONDO, fg=LETRA, font=(FUENTE, 11), justify="left", anchor="w", wraplength=int(340 * k))
        self.botones = tk.Frame(marco, bg=FONDO)
        self.contesta = None
        for texto, vale, color in (("Correr", True, CELESTE), ("No", False, TENUE)):
            b = tk.Label(self.botones, text=texto, bg=color, fg=FONDO, font=(FUENTE, 10, "bold"), padx=int(14 * k), pady=int(3 * k), cursor="hand2")
            b.pack(side="left", padx=(0, int(8 * k)))
            b.bind("<ButtonRelease-1>", lambda _, vale=vale: self.contestar(vale))
        self.partes = [self.raiz, marco, arriba, *arriba.winfo_children(), self.cuerpo]
        for parte in self.partes:
            if parte is not cruz:
                parte.config(cursor="hand2")
                if parte is not self.raiz:  # un clic adentro ya le llega tambien a la ventana
                    parte.bind("<Button-1>", self.agarrar)
                    parte.bind("<B1-Motion>", self.arrastrar)
                    parte.bind("<ButtonRelease-1>", self.soltar)
        self.raiz.bind("<Enter>", lambda _: self.pintar(ENCIMA))
        self.raiz.bind("<Leave>", lambda _: self.pintar(FONDO))
        self.raiz.update_idletasks()
        u.GetParent.restype = ctypes.c_void_p
        u.GetParent.argtypes = [ctypes.c_void_p]
        u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        self.ventana = u.GetParent(self.raiz.winfo_id()) or self.raiz.winfo_id()
        self.estilo(False)
        self.raiz.deiconify()
        self.ubicar()
        self.raiz.update()
        self.estilo(False)
        if antes:
            u.SetForegroundWindow(antes)  # Tk se queda con el foco al aparecer: se lo devuelve a la ventana de antes
        self.raiz.after(100, self.latido)

    def pintar(self, color):
        for parte in self.partes:
            parte.config(bg=color)

    def estilo(self, atravesable):
        """Nunca saca el foco. Mientras Sky maneja la compu, ademas, los clics lo atraviesan."""
        u = ctypes.windll.user32
        e = u.GetWindowLongPtrW(self.ventana, -20) | NO_ACTIVA | HERRAMIENTA
        u.SetWindowLongPtrW(self.ventana, -20, e | ATRAVESABLE if atravesable else e & ~ATRAVESABLE)

    def agarrar(self, e):
        self.agarrado, self.movido = (e.x_root - self.raiz.winfo_x(), e.y_root - self.raiz.winfo_y()), False
        self.desde = (e.x_root, e.y_root)

    def arrastrar(self, e):
        if not self.movido and max(abs(e.x_root - self.desde[0]), abs(e.y_root - self.desde[1])) < 6 * self.k:
            return  # un clic con la mano temblando no es un arrastre
        self.movido = True
        x, y = e.x_root - self.agarrado[0], e.y_root - self.agarrado[1]
        self.esquina = (x + self.raiz.winfo_width(), y + self.raiz.winfo_height())
        self.ubicar()

    def soltar(self, _):
        if not self.movido:
            self.al_tocar()
            return
        try:
            LUGAR.parent.mkdir(exist_ok=True)
            LUGAR.write_text(json.dumps(self.esquina))
        except OSError:
            pass  # queda donde lo dejo, solo que no se acuerda la proxima

    def ubicar(self):
        """Crece hacia arriba y a la izquierda desde su esquina, sin salirse del monitor donde esta."""

        class Rect(ctypes.Structure):
            _fields_ = [(n, ctypes.c_long) for n in ("izq", "arriba", "der", "abajo")]

        class Monitor(ctypes.Structure):
            _fields_ = [("tam", ctypes.c_ulong), ("entero", Rect), ("libre", Rect), ("cual", ctypes.c_ulong)]

        class Punto(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        u = ctypes.windll.user32
        u.MonitorFromPoint.restype = ctypes.c_void_p
        u.MonitorFromPoint.argtypes = [Punto, ctypes.c_ulong]
        u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.raiz.update_idletasks()
        ancho, alto, m = self.raiz.winfo_reqwidth(), self.raiz.winfo_reqheight(), int(16 * self.k)
        info = Monitor(tam=ctypes.sizeof(Monitor))
        # el mas cercano (2) a donde lo dejaron, por si desenchufaron ese monitor; sin lugar guardado, el principal
        p = Punto(self.esquina[0] - ancho // 2, self.esquina[1] - alto // 2) if self.esquina else Punto(0, 0)
        u.GetMonitorInfoW(u.MonitorFromPoint(p, 2), ctypes.byref(info))
        r = info.libre
        x, y = self.esquina or (r.der - m, r.abajo - m)
        x, y = max(r.izq, min(x, r.der) - ancho), max(r.arriba, min(y, r.abajo) - alto)
        self.raiz.geometry(f"{x:+d}{y:+d}" if x >= 0 and y >= 0 else f"+{x}+{y}")

    def mostrar(self, estado, texto=None, segundos=0, trabajando=False):
        """texto None deja el que esta; segundos > 0 lo borra despues de ese rato."""
        self.pedidos.put((estado, texto, segundos, trabajando))

    def preguntar(self, estado, texto, contesta):
        """Muestra el texto con Correr y No, y llama a contesta(True o False) con el clic."""
        self.pedidos.put((estado, texto, 0, contesta))

    def contestar(self, vale):
        contesta, self.contesta = self.contesta, None
        self.botones.pack_forget()
        self.poner("")
        if contesta:
            contesta(vale)

    def cerrar(self):
        self.pedidos.put(None)

    def poner(self, texto):
        self.cuerpo.config(text=texto)
        if texto:
            self.cuerpo.pack(fill="x", pady=(int(4 * self.k), 0))
        else:
            self.cuerpo.pack_forget()
        self.ubicar()

    def latido(self):
        while not self.pedidos.empty():
            pedido = self.pedidos.get_nowait()
            if pedido is None:
                self.raiz.destroy()
                return
            estado, texto, segundos, trabajando = pedido
            pregunta = trabajando if callable(trabajando) else None
            if self.contesta and not pregunta:
                continue  # hay un comando esperando el clic: que otro mensaje no lo cambie por abajo
            self.estilo(trabajando is True)
            self.estado.config(text=estado)
            if pregunta:
                self.contesta = pregunta
                self.botones.pack(side="bottom", anchor="w", pady=(int(8 * self.k), 0))
            if texto is not None:
                if self.vuelve:
                    self.raiz.after_cancel(self.vuelve)
                self.vuelve = self.raiz.after(int(segundos * 1000), lambda: self.poner("")) if segundos else None
                self.poner(texto)
            else:
                self.ubicar()
        self.raiz.after(100, self.latido)
