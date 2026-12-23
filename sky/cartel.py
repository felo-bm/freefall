# El cartelito de Sky: abajo a la derecha, siempre a la vista mientras el microfono esta abierto. Es un boton:
# un clic y escucha sin que haya que decir "Sky". Arrastrandolo se mueve, y recuerda el lugar.
# La raya lo minimiza (sigue escuchando y vuelve cuando lo llaman) y la cruz lo apaga.
# Lo que Sky contesta no va ahi: sale escrito sobre la pantalla, en un globo negro que se deja atravesar por los clics.
# Solo lo toca el hilo principal; los otros piden por `mostrar`.
import ctypes
import json
import pathlib
import queue
import tkinter as tk
from tkinter import font as fuentes

FONDO, ENCIMA, CELESTE, LETRA, TENUE = "#0B1220", "#17263F", "#6CB8FF", "#EEF4FB", "#8494A8"
FUENTE = "Segoe UI Variable Text"
NO_ACTIVA, HERRAMIENTA, ATRAVESABLE = 0x08000000, 0x80, 0x20

LUGAR = pathlib.Path.home() / ".sky" / "cartel.json"  # la esquina de abajo a la derecha


class Rect(ctypes.Structure):
    _fields_ = [(n, ctypes.c_long) for n in ("izq", "arriba", "der", "abajo")]


class Monitor(ctypes.Structure):
    _fields_ = [("tam", ctypes.c_ulong), ("entero", Rect), ("libre", Rect), ("cual", ctypes.c_ulong)]


class Punto(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def monitor(x, y, entero=False):
    """El rectangulo del monitor mas cercano a ese punto, sin la barra de tareas salvo que se pida entero."""
    u = ctypes.windll.user32
    u.MonitorFromPoint.restype = ctypes.c_void_p
    u.MonitorFromPoint.argtypes = [Punto, ctypes.c_ulong]
    u.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    info = Monitor(tam=ctypes.sizeof(Monitor))
    u.GetMonitorInfoW(u.MonitorFromPoint(Punto(x, y), 2), ctypes.byref(info))
    return info.entero if entero else info.libre


def manija(ventana):
    """La ventana de Windows que envuelve a una de Tk."""
    u = ctypes.windll.user32
    u.GetParent.restype = ctypes.c_void_p
    u.GetParent.argtypes = [ctypes.c_void_p]
    u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    u.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    return u.GetParent(ventana.winfo_id()) or ventana.winfo_id()


def esconder_de_capturas(ventana, si):
    """Mientras Sky trabaja mira la pantalla con capturas: que su propio texto no le tape la app."""
    ctypes.windll.user32.SetWindowDisplayAffinity(ventana, 0x11 if si else 0)


class Globo:
    """El texto de Sky sobre la pantalla: letra blanca en negro, abajo al medio del monitor del mouse. Se escribe solo y se va solo."""

    def __init__(self, raiz, k):
        self.raiz, self.k = raiz, k
        self.v = tk.Toplevel(raiz)
        self.v.overrideredirect(True)
        self.v.attributes("-topmost", True, "-alpha", 0)
        self.v.configure(bg="#000000")
        self.letra = tk.Label(self.v, bg="#000000", fg="#FFFFFF", justify="left", anchor="nw")
        self.letra.place(x=0, y=0)
        self.v.geometry("1x1+0+0")
        self.v.update_idletasks()
        self.ventana, self.turno = manija(self.v), None
        u = ctypes.windll.user32
        u.SetWindowLongPtrW(self.ventana, -20, u.GetWindowLongPtrW(self.ventana, -20) | NO_ACTIVA | HERRAMIENTA | ATRAVESABLE)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(self.ventana), 33, ctypes.byref(ctypes.c_int(2)), 4)  # puntas redondeadas

    def renglones(self, texto, f, ancho):
        """Los cortes se calculan antes: si no, las palabras saltan de renglon mientras se escriben."""
        salida = []
        for parrafo in texto.split("\n"):
            renglon = ""
            for palabra in parrafo.split(" "):
                while f.measure(palabra) > ancho:  # una ruta larga, sin espacios
                    n = next(n for n in range(len(palabra), 0, -1) if f.measure(palabra[:n]) <= ancho)
                    salida.append(palabra[:n])
                    palabra = palabra[n:]
                if renglon and f.measure(f"{renglon} {palabra}") > ancho:
                    salida.append(renglon)
                    renglon = palabra
                else:
                    renglon = f"{renglon} {palabra}" if renglon else palabra
            salida.append(renglon)
        return "\n".join(salida)

    def escribir(self, texto, segundos=0, marcas=()):
        if self.turno:
            self.raiz.after_cancel(self.turno)
        r = monitor(*self.raiz.winfo_pointerxy())
        largo = len(texto)
        f = fuentes.Font(family=FUENTE, size=22 if largo < 100 else 16 if largo < 320 else 12, weight="bold" if largo < 100 else "normal")
        m = int(18 * self.k)
        texto = self.renglones(texto, f, min(int(820 * self.k), r.der - r.izq - 6 * m))
        ancho = max(f.measure(x) for x in texto.split("\n")) + 2 * m
        alto = f.metrics("linespace") * (texto.count("\n") + 1) + int(1.4 * m)
        self.letra.config(font=f, text="")
        self.letra.place(x=m, y=int(0.7 * m))
        x, y = (r.izq + r.der - ancho) // 2, r.abajo - alto - int(56 * self.k)
        aire = int(50 * self.k)  # el aro y su nombre
        if any(x1 - aire < x + ancho and x2 + aire > x and y1 - aire < y + alto and y2 + aire > y for (x1, y1, x2, y2), _ in marcas):
            y = r.arriba + int(56 * self.k)  # que no tape lo que esta mostrando
        self.v.geometry(f"{ancho}x{alto}+{x}+{y}")
        self.v.attributes("-alpha", 0.92)
        self.v.lift()
        self.queda = int(1000 * (segundos or min(45, 4 + largo / 13)))  # se lee a unas 13 letras por segundo
        self.paso(texto, 0)

    def paso(self, texto, n):
        n += 1 + len(texto) // 60  # nunca tarda mas de 1,5 segundos en escribirse
        self.letra.config(text=texto[:n])
        self.turno = self.raiz.after(20, self.paso, texto, n) if n < len(texto) else self.raiz.after(self.queda, self.irse, 0.92)

    def irse(self, alfa=0.0):
        if self.turno:
            self.raiz.after_cancel(self.turno)
        alfa -= 0.12
        self.v.attributes("-alpha", max(0, alfa))
        self.turno = self.raiz.after(25, self.irse, alfa) if alfa > 0 else None


class Marcas:
    """Lo que Sky marca sobre la pantalla: un aro alrededor de donde hay que tocar, con su nombre. Los clics lo atraviesan."""

    NADA, COLOR = "#010203", "#FF6B35"  # NADA es el color que Windows vuelve transparente

    def __init__(self, raiz, k):
        self.raiz, self.k = raiz, k
        self.v = tk.Toplevel(raiz)
        self.v.overrideredirect(True)
        self.v.attributes("-topmost", True, "-alpha", 0, "-transparentcolor", self.NADA)
        self.lienzo = tk.Canvas(self.v, bg=self.NADA, highlightthickness=0)
        self.lienzo.pack(fill="both", expand=True)
        self.v.geometry("1x1+0+0")
        self.v.update_idletasks()
        self.ventana, self.turno = manija(self.v), None
        u = ctypes.windll.user32
        u.SetWindowLongPtrW(self.ventana, -20, u.GetWindowLongPtrW(self.ventana, -20) | NO_ACTIVA | HERRAMIENTA | ATRAVESABLE)

    def borrar(self):
        if self.turno:
            self.raiz.after_cancel(self.turno)
            self.turno = None
        self.lienzo.delete("all")
        self.v.attributes("-alpha", 0)

    def dibujar(self, marcas):
        self.borrar()
        if not marcas:
            return
        k, c = self.k, self.lienzo
        x1, y1, x2, y2 = marcas[0][0]
        r = monitor((x1 + x2) // 2, (y1 + y2) // 2, entero=True)
        ancho, alto = r.der - r.izq, r.abajo - r.arriba
        self.v.geometry(f"{ancho}x{alto}+{r.izq}+{r.arriba}")
        f = fuentes.Font(family=FUENTE, size=12, weight="bold")
        for (x1, y1, x2, y2), que in marcas:
            aire = int(8 * k)
            x1, y1, x2, y2 = x1 - r.izq - aire, y1 - r.arriba - aire, x2 - r.izq + aire, y2 - r.arriba + aire
            for grosor, color in ((int(8 * k), "#000000"), (int(4 * k), self.COLOR)):  # borde negro: se ve sobre cualquier fondo
                self.aro(x1, y1, x2, y2, grosor, color)
            if que:
                w, h = f.measure(que) + int(16 * k), f.metrics("linespace") + int(8 * k)
                x = max(4, min((x1 + x2 - w) // 2, ancho - w - 4))
                y = y1 - h - int(8 * k) if y1 - h - int(8 * k) > 4 else min(y2 + int(8 * k), alto - h - 4)
                c.create_rectangle(x, y, x + w, y + h, fill="#000000", outline=self.COLOR, width=max(1, int(k)))
                c.create_text(x + w // 2, y + h // 2, text=que, fill="#FFFFFF", font=f)
        self.v.attributes("-alpha", 1)
        self.v.lift()
        self.latir(0)

    def aro(self, x1, y1, x2, y2, grosor, color):
        """Redondo si es casi cuadrado; si es ancho, un rectangulo de puntas redondas."""
        g = min((y2 - y1) / 2, (x2 - x1) / 2, 26 * self.k)
        puntos = [x1 + g, y1, x2 - g, y1, x2, y1, x2, y1 + g, x2, y2 - g, x2, y2, x2 - g, y2, x1 + g, y2, x1, y2, x1, y2 - g, x1, y1 + g, x1, y1]
        dobles = [n for i in range(0, 24, 2) for n in (puntos[i:i + 2] * (1 if i % 6 == 4 else 2))]
        self.lienzo.create_polygon(dobles, smooth=True, fill="", outline=color, width=grosor, tags="color" if color == self.COLOR else "borde")

    def latir(self, n):
        self.lienzo.itemconfig("color", width=int((4 + 2 * (n % 2)) * self.k))
        self.turno = self.raiz.after(450, self.latir, n + 1)


class Cartel:
    def __init__(self, al_cerrar, al_tocar):
        self.pedidos = queue.Queue()
        self.al_tocar = al_tocar
        self.agarrado, self.movido = (0, 0), False
        try:
            self.esquina = tuple(int(n) for n in json.loads(LUGAR.read_text()))[:2]
        except (OSError, ValueError, TypeError):
            self.esquina = None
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
        self.cruz, self.al_cerrar, self.armada = cruz, al_cerrar, None
        cruz.bind("<Button-1>", lambda _: self.apagar())
        menos = tk.Label(arriba, text="–", bg=FONDO, fg=TENUE, font=(FUENTE, 11, "bold"), cursor="hand2")
        menos.pack(side="right", padx=(int(12 * k), 0))
        menos.bind("<Button-1>", lambda _: self.esconder(True))
        self.oculto = self.atravesable = False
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
            if parte not in (cruz, menos):
                parte.config(cursor="hand2")
                if parte is not self.raiz:  # un clic adentro ya le llega tambien a la ventana
                    parte.bind("<Button-1>", self.agarrar)
                    parte.bind("<B1-Motion>", self.arrastrar)
                    parte.bind("<ButtonRelease-1>", self.soltar)
        self.raiz.bind("<Enter>", lambda _: self.pintar(ENCIMA))
        self.raiz.bind("<Leave>", lambda _: self.pintar(FONDO))
        self.raiz.update_idletasks()
        self.ventana = manija(self.raiz)
        self.globo, self.marcas = Globo(self.raiz, k), Marcas(self.raiz, k)
        self.estilo(False)
        self.raiz.deiconify()
        self.ubicar()
        self.raiz.update()
        self.estilo(False)
        if antes:
            u.SetForegroundWindow(antes)  # Tk se queda con el foco al aparecer: se lo devuelve a la ventana de antes
        self.raiz.after(100, self.latido)

    def esconder(self, si):
        """Minimizado no se ve ni recibe clics, pero Sky sigue escuchando."""
        self.oculto = si
        self.raiz.attributes("-alpha", 0 if si else 0.94)
        self.estilo(self.atravesable)
        if not si:
            self.raiz.lift()

    def aparecer(self):
        """Lo llamaron: vuelve si estaba minimizado. Se puede pedir desde cualquier hilo."""
        self.pedidos.put("aparecer")

    def apagar(self):
        """Dos clics: arriba a la derecha, la cruz queda justo sobre las de las otras ventanas y se tocaba sin querer."""
        if self.armada:
            self.raiz.after_cancel(self.armada)
            self.al_cerrar()
            return

        def desarmar():
            self.armada = None
            self.cruz.config(text="✕", fg=TENUE)
            self.ubicar()

        self.cruz.config(text="¿Apagar? ✕", fg="#FF6B35")
        self.ubicar()
        self.armada = self.raiz.after(4000, desarmar)

    def pintar(self, color):
        for parte in self.partes:
            parte.config(bg=color)

    def estilo(self, atravesable):
        """Nunca saca el foco. Mientras Sky maneja la compu, ademas, los clics lo atraviesan."""
        self.atravesable = atravesable
        u = ctypes.windll.user32
        e = u.GetWindowLongPtrW(self.ventana, -20) | NO_ACTIVA | HERRAMIENTA
        u.SetWindowLongPtrW(self.ventana, -20, e | ATRAVESABLE if atravesable or self.oculto else e & ~ATRAVESABLE)
        for v in (self.ventana, self.globo.ventana):
            esconder_de_capturas(v, atravesable)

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
        self.raiz.update_idletasks()
        ancho, alto, m = self.raiz.winfo_reqwidth(), self.raiz.winfo_reqheight(), int(16 * self.k)
        # el mas cercano (2) a donde lo dejaron, por si desenchufaron ese monitor; sin lugar guardado, el principal
        r = monitor(self.esquina[0] - ancho // 2, self.esquina[1] - alto // 2) if self.esquina else monitor(0, 0)
        x, y = self.esquina or (r.der - m, r.abajo - m)
        x, y = max(r.izq, min(x, r.der) - ancho), max(r.arriba, min(y, r.abajo) - alto)
        self.raiz.geometry(f"+{x}+{y}")

    def mostrar(self, estado, texto=None, trabajando=False, segundos=0):
        """El estado va en el cartelito y el texto, si hay, sobre la pantalla. Sin `segundos` queda lo que se tarda en leerlo."""
        self.pedidos.put((estado, texto, trabajando, segundos))

    def preguntar(self, estado, texto, contesta):
        """Muestra el texto con Correr y No, y llama a contesta(True o False) con el clic."""
        self.pedidos.put((estado, texto, contesta, 0))

    def marcar(self, texto, marcas, segundos=0):
        """Dibuja las marcas y escribe el texto. Sin marcas, borra las que haya."""
        self.pedidos.put(("Mostrando · te escucho", texto, tuple(marcas), segundos))

    def borrar_marcas(self):
        self.pedidos.put("borrar")

    def sin_mi(self, si):
        """Para sacar una foto de la pantalla sin lo que dibuja Sky."""
        for v in (self.ventana, self.globo.ventana, self.marcas.ventana):
            esconder_de_capturas(v, si)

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
            if pedido == "borrar":
                self.marcas.borrar()
                continue
            if pedido == "aparecer":
                if self.oculto:
                    self.esconder(False)
                continue
            estado, texto, trabajando, segundos = pedido
            pregunta = trabajando if callable(trabajando) else None
            marcas = trabajando if isinstance(trabajando, tuple) else ()
            if isinstance(trabajando, tuple):
                self.marcas.dibujar(marcas)
            if texto and not pregunta:
                self.globo.escribir(texto, segundos, marcas)
            if self.contesta and not pregunta:
                continue  # hay un comando esperando el clic: que otro mensaje no lo cambie por abajo
            self.estilo(trabajando is True)
            self.estado.config(text=estado)
            if pregunta:
                self.globo.irse()
                if self.oculto:
                    self.esconder(False)  # hay que ver el comando y los botones
                self.contesta = pregunta
                self.botones.pack(side="bottom", anchor="w", pady=(int(8 * self.k), 0))
                self.poner(texto)
            else:
                self.ubicar()
        self.raiz.after(100, self.latido)
