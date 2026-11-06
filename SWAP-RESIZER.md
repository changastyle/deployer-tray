# Swap Resizer

Aplicación de escritorio en **PyQt6** para monitorizar y redimensionar el
swapfile (`/swapfile`) en Linux, con estilo inspirado en el Monitor del
Sistema de GNOME. Vive en la carpeta [`swap-resizer/`](swap-resizer/).

![Swap Resizer](swap-resizer/readme/readme.png)

## Características

- **Anillo interactivo arrastrable** — arrastra sobre el círculo para elegir
  el nuevo tamaño del swap (escala 1–32 GB). El arco azul muestra la
  selección y una manija marca su final.
- **Quesito de uso (estilo GNOME)** — el interior del anillo muestra el
  porcentaje de swap usado con relleno de color:
  - Verde < 60 %
  - Naranja < 85 %
  - Rojo ≥ 85 %
- **Chip central** — tamaño elegido y GB usados actuales, siempre legible
  sobre el quesito.
- **Panel de recursos** — mini-quesitos con texto para `Memoria`
  (usada, % y caché) e `Intercambio` (usado y % del total), actualizados
  cada 2 segundos.
- **Barra de progreso** — espejo del uso actual del swap.
- **Control de swappiness** — slider con etiquetas en los extremos y una
  descripción dinámica que explica cada rango. Se aplica al vuelo y de forma
  persistente (`/etc/sysctl.d/99-swappiness.conf`).
- **Elevación gráfica** — las operaciones privilegiadas usan `pkexec`
  (diálogo de contraseña del sistema; no hace falta lanzar la app como root).

## Requisitos

- Python 3.10+
- Swap configurado como archivo en `/swapfile` (entrada en `/etc/fstab`)
- `pkexec` (polkit) — presente en la mayoría de escritorios Linux
- `libxcb-cursor0` — necesaria para Qt ≥ 6.5 en X11:

  ```bash
  sudo apt install libxcb-cursor0
  ```

## Instalación

```bash
cd swap-resizer
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Alternativa con paquetes del sistema (Ubuntu/Debian):

```bash
sudo apt install python3-pyqt6
```

## Uso

```bash
.venv/bin/python swap_resizer.py
```

### Redimensionar el swap

1. Arrastra el anillo hasta el tamaño deseado (1–32 GB).
2. Pulsa **Aplicar nuevo tamaño**.
3. Confirma e introduce tu contraseña cuando la pida `pkexec`.

Internamente ejecuta `apply_swap.sh`, que hace:

```bash
swapoff /swapfile
fallocate -l <N>G /swapfile   # (fallback a dd si falla)
chmod 600 /swapfile
mkswap /swapfile
swapon /swapfile
```

### Ajustar el swappiness

`vm.swappiness` (0–100) controla la tendencia de Linux a mover cosas de
la RAM al swap:

- **0–10 Bajo** — el swap solo se usa cuando la RAM está casi llena.
  Recomendado con 8 GB+ de RAM.
- **11–30 Moderado** — usa swap solo si la RAM empieza a escasear.
- **31–60 Medio** — valor por defecto; usa swap aunque quede RAM libre.
- **61–100 Alto** — envía memoria al swap pronto y a menudo. Más RAM libre,
  pero más lento y más desgaste del SSD.

Mueve el slider y pulsa **Aplicar swappiness (permanente)**. El cambio se
aplica al instante (`sysctl -w`) y sobrevive a reinicios.

## Estructura

```
swap-resizer/
├── swap_resizer.py     # GUI principal (PyQt6)
├── apply_swap.sh       # script privilegiado que redimensiona /swapfile
├── requirements.txt    # PyQt6
└── README.md           # documentación dentro de la carpeta
```

## Notas y avisos

- Al redimensionar, **el swap se desactiva temporalmente**. Si el swap está
  muy lleno y la RAM justa, libera memoria antes de aplicar.
- El tamaño persiste tras reinicio gracias a la entrada de `/swapfile`
  en `/etc/fstab`; no hace falta tocarla.
- `fallocate` no funciona en todos los sistemas de archivos (p. ej. btrfs);
  el script recurre a `dd` automáticamente.
- Si Qt no arranca con el error `xcb-cursor0 ... is needed`, instala
  `libxcb-cursor0` (ver Requisitos).
