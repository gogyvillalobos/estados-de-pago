# Gestión de Contrato

Sitio: https://gestion-de-contrato.vercel.app

Aplicación web para cargar, analizar y controlar estados de pago (EP) mensuales por contrato.

## Qué hace

- **Ingreso con usuario y contraseña**, con dos perfiles:
  - **Administrador**: gestiona todo (contratos, EP, estados, alertas) y los usuarios (crear, editar perfil, restablecer contraseña, desactivar). Ve la bitácora.
  - **Usuario**: sube Excel, ve el panel, los EP, los reportes y las alertas; edita su perfil y contraseña.
- **Carga de Excel** (uno o varios a la vez). Detecta automáticamente:
  - la hoja del EP (p. ej. `ESTADO DE PAGO`) y sus encabezados, aunque tengan 2 o 3 niveles combinados;
  - columnas de ítem, descripción, unidad, cantidad, precio, total, avance físico y financiero (anterior / presente / acumulado) y % de avance;
  - la **carátula** (valor del contrato, cobrado a la fecha, pagado al EP anterior, reajustes, descuentos, IVA y total a facturar);
  - N° de EP, mes y N° de contrato. Si el contrato no existe, lo crea.
  - Si algo no se reconoce con seguridad, muestra una pantalla para corregir el mapeo de columnas y lo recuerda para ese contrato.
- **Alertas automáticas**:
  - *Entre meses*: el acumulado de cada partida del mes anterior debe ser igual al "anterior" del mes actual; también el total, la carátula (cobrado a la fecha vs pagado al EP anterior) y los reajustes acumulados. Partidas que desaparecen, precios unitarios modificados, meses faltantes y numeración no correlativa.
  - *Dentro del EP*: anterior + período = acumulado, cantidad × precio = monto, suma de partidas = fila de total, carátula = detalle, IVA = 19%, neto + IVA = total, partidas sobre el 100% del contratado, acumulado sobre el valor del contrato, N° de contrato o período distintos entre hojas.
  - Las alertas se pueden marcar como resueltas con un comentario (administrador).
- **Reportes**: panel anual con matriz contrato × mes (con semáforo y meses sin EP), gráfico mensual, ficha por contrato (evolución, avance, saldo, montos por partida y mes) y exportación a Excel (año, contrato o EP).

## Publicarla en Vercel con un clic

[![Deploy with Vercel](https://vercel.com/button)](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2Fgogyvillalobos%2Festados-de-pago&project-name=estados-de-pago&repository-name=plataforma-estados-de-pago&env=ADMIN_EMAIL,ADMIN_PASSWORD&envDescription=Correo%20y%20contrase%C3%B1a%20inicial%20del%20primer%20administrador%20%28se%20pedir%C3%A1%20cambiarla%20al%20ingresar%29.&stores=%5B%7B%22type%22%3A%22integration%22,%22protocol%22%3A%22storage%22,%22productSlug%22%3A%22neon%22,%22integrationSlug%22%3A%22neon%22%7D%5D)

El botón crea el proyecto en Vercel, una base de datos Neon Postgres gratuita y pide el correo y la contraseña del primer administrador. `SECRET_KEY` es opcional: si no se define, se deriva de la base de datos.

## Publicarla en Vercel (paso a paso, alternativa manual)

Requisitos: una cuenta de GitHub y una cuenta de Vercel (se puede crear con la misma cuenta de GitHub).

1. **Subir el código a GitHub**: crea un repositorio privado (por ejemplo `estados-de-pago`) y sube el contenido de esta carpeta.
2. **Crear el proyecto en Vercel**: en https://vercel.com/new elige *Import Git Repository*, selecciona el repositorio y presiona *Deploy*. Vercel detecta que es una app Flask (archivo `wsgi.py`).
3. **Crear la base de datos**: en el proyecto de Vercel ve a *Storage* → *Create Database* → **Neon (Postgres)** → plan Free → *Connect* al proyecto. Esto crea automáticamente la variable `DATABASE_URL`.
4. **Variables de entorno**: en *Settings* → *Environment Variables* agrega:
   - `SECRET_KEY`: una cadena larga y aleatoria (mínimo 40 caracteres).
   - `ADMIN_EMAIL`: el correo del primer administrador.
   - `ADMIN_PASSWORD`: una contraseña inicial (se pedirá cambiarla en el primer ingreso).
5. **Volver a desplegar**: en *Deployments* → menú `…` del último → *Redeploy* (para que tome la base de datos y las variables).
6. Abre `https://<tu-proyecto>.vercel.app`, ingresa con el correo y la contraseña inicial y define tu nueva contraseña.

Las tablas se crean solas en el primer ingreso. Los Excel originales se guardan en la base de datos (cada EP pesa ~0,5 MB; el plan gratuito de Neon admite 0,5 GB, unas 800 cargas).

## Ejecutar en un computador (opcional)

```bash
python -m venv venv
source venv/bin/activate        # en Windows: venv\Scripts\activate
pip install -r requirements.txt
python wsgi.py                  # abre http://localhost:5000
```

Sin `DATABASE_URL` usa una base SQLite local en `instance/`. El administrador inicial es `ADMIN_EMAIL` / `ADMIN_PASSWORD` (por defecto `admin@estadosdepago.cl` / `CambiarEsta123`).

## Pruebas

```bash
pip install pytest
pytest -q
```

`tests/test_codelco.py` usa los EP reales del contrato 4600030884 si se indica la carpeta con `EJEMPLOS_EDP=/ruta/a/ejemplos`.

## Estructura

- `app/excel_parser.py`: lectura flexible de Excel y carátula.
- `app/analisis.py`: validaciones y alertas.
- `app/estados.py`, `app/reportes.py`, `app/contratos.py`, `app/admin.py`, `app/auth.py`: pantallas.
- `app/templates/`: HTML (Bootstrap). `public/vendor/`: Bootstrap, iconos y Chart.js servidos localmente.
