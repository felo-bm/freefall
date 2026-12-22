# El cartelito de Sky: abajo a la derecha, siempre a la vista mientras el microfono esta abierto. Es un boton:
# un clic y escucha sin que haya que decir "Sky". La cruz lo apaga.
# Solo lo toca el hilo principal; los otros piden por `mostrar`.
import ctypes
import queue
import tkinter as tk

FONDO, ENCIMA, CELESTE, LETRA, TENUE = "#0B1220", "#17263F", "#6CB8FF", "#EEF4FB", "#8494A8"
FUENTE = "Segoe UI Variable Text"
NO_ACTIVA, HERRAMIENTA, ATRAVESABLE = 0x08000000, 0x80, 0x20


class Cartel:
    def __init__(self, al_cerrar, al_tocar):
        self.pedidos = queue.Queue()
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
        self.partes = [self.raiz, marco, arriba, *arriba.winfo_children(), self.cuerpo]
        for parte in self.partes:
            if parte is not cruz:
                parte.config(cursor="hand2")
                if parte is not self.raiz:  # un clic adentro ya le llega tambien a la ventana
                    parte.bind("<Button-1>", lambda _: al_tocar())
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

    def ubicar(self):
        class Rect(ctypes.Structure):
            _fields_ = [(n, ctypes.c_long) for n in ("izq", "arriba", "der", "abajo")]

        r = Rect()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(r), 0)  # el area libre, sin la barra de tareas
        self.raiz.update_idletasks()
        m = int(16 * self.k)
        self.raiz.geometry(f"+{r.der - self.raiz.winfo_reqwidth() - m}+{r.abajo - self.raiz.winfo_reqheight() - m}")

    def mostrar(self, estado, texto=None, segundos=0, trabajando=False):
        """texto None deja el que esta; segundos > 0 lo borra despues de ese rato."""
        self.pedidos.put((estado, texto, segundos, trabajando))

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
            self.estado.config(text=estado)
            self.estilo(trabajando)
            if texto is not None:
                if self.vuelve:
                    self.raiz.after_cancel(self.vuelve)
                self.vuelve = self.raiz.after(int(segundos * 1000), lambda: self.poner("")) if segundos else None
                self.poner(texto)
            else:
                self.ubicar()
        self.raiz.after(100, self.latido)
