# ClashBot · despliegue Python

Panel multiclán para líderes y sublíderes, con consultas por Discord, Telegram y WhatsApp. La aplicación web y el sincronizador funcionan en Python. El puente de WhatsApp usa Node.js y funciona como un servicio independiente. Las reglas que se deben conservar en cada cambio están en [AGENTS.md](AGENTS.md).

## Docker en Windows

Con Docker Desktop abierto en modo Linux, descomprimí el proyecto, abrí PowerShell en la carpeta y ejecutá:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Iniciar-Docker.ps1
```

El script muestra el usuario y contraseña de la primera instalación y abre el puerto local **18080**. Entrá en [http://localhost:18080](http://localhost:18080) y cambiá la contraseña desde **Mi cuenta**. Al ejecutar el script de nuevo se reutilizan la base y las sesiones existentes.

En Linux o macOS, podés generar `.env` con `python3 preparar.py` y arrancar con `docker compose up -d --build --wait`. La web es el único servicio que publica un puerto. Para producción, configurá HTTPS delante de la web y cambiá `COOKIE_SECURE=1`.

## Bot-Hosting.net

Subí y extraé el mismo ZIP en la raíz del despliegue. Elegí Python 3.12 y configurá **bot_hosting.py** como archivo de inicio. El panel instala `requirements.txt` y el programa abre la web en el puerto asignado (`SERVER_PORT`) junto con el sincronizador. Activá el subdominio HTTPS del despliegue.

Configurá `APP_SECRET`, `BOOTSTRAP_ADMIN`, `BOOTSTRAP_PASSWORD` y `COOKIE_SECURE=1` en las variables del panel o en un archivo privado `.env`. `APP_SECRET` requiere al menos 32 caracteres y la contraseña inicial, 12. Si migrás desde Docker, conservá el mismo `APP_SECRET` y colocá el respaldo SQLite en `data/royale.sqlite3` con el servidor apagado. El arranque usa esa ruta por defecto. No ejecutes `worker.py` por separado en ese mismo despliegue.

Para WhatsApp, usá otro despliegue compatible con Node.js 22+ o tu puente actual en Docker. La carpeta del puente es `bridge/`, su archivo de inicio es `index.mjs` y usa su propio `package.json`. Configurá `BRIDGE_URL` con la URL HTTPS pública del panel y el mismo `BRIDGE_KEY` privado en el panel Python y el puente. Conservá los datos de sesión del puente para evitar vincular nuevamente el QR.

## Hosting con Python

El proveedor debe ofrecer Python 3.11 o posterior, almacenamiento persistente local y un proceso de fondo continuo. La web puede arrancar como WSGI. La actualización cada cinco minutos y la conexión permanente con Discord requieren el proceso `worker.py` en ejecución.

1. Descomprimí el proyecto y, en la carpeta de la aplicación, ejecutá:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   python preparar.py
   ```

2. Configurá `COOKIE_SECURE=1` con el dominio de producción HTTPS. Si el hosting ofrece Passenger/WSGI, usá `passenger_wsgi.py` y el entorno virtual anterior. Si admite un comando de inicio:

   ```bash
   waitress-serve --listen=0.0.0.0:18080 --threads=8 app:app
   ```

3. Como proceso independiente y supervisado, ejecutá `.venv/bin/python worker.py` en la misma carpeta. Si el hosting cambia el directorio de trabajo, usá una ruta absoluta para `DATABASE_PATH` y la misma ruta en ambos procesos. Usá un solo sincronizador y una base SQLite sobre un volumen local persistente con bloqueo de archivos.
4. Para WhatsApp instalá Node.js 22+ en el mismo host o en uno separado. En `bridge/`, ejecutá `npm ci --omit=dev` y `npm start` como proceso supervisado. Pasale `BRIDGE_KEY` con el mismo valor de `.env`, `BRIDGE_URL` con la URL HTTPS del panel y, si corresponde, `WA_DATA` con un directorio privado y persistente. Usá una sola instancia del puente. En un hosting solo Python, podés correr el puente en un VPS o PC con Docker.
5. Si tu hosting asigna otro puerto, sustituilo en el comando `waitress-serve`. Usá un servicio con IPv4 de salida autorizada para la clave de Supercell o configurá un proxy válido con `ROYALE_API_BASE` en el proceso de sincronización.

Si administrás el proxy inverso, configurá los límites por IP allí. El panel usa la IP de la conexión recibida e ignora encabezados reenviados sin configuración explícita del servidor.

## Configuración desde la web

- **Configuración → Credenciales y sincronización.** Guardá la clave de Clash Royale y autorizá en Supercell la IP pública de salida **del servidor**. Cargá el dominio público HTTPS y el límite global de consultas. Los tokens se cifran con un secreto derivado de `APP_SECRET`.
- **Configuración → Clanes y accesos.** Agregá el tag del clan y creá los accesos de líder y sublíder. El líder conecta sus plataformas desde Configuración del clan. Ambos roles pueden consultar estadísticas y exportar CSV de ese clan. Los roles del panel se asignan en Configuración.
- **Discord.** En [Discord Developer Portal](https://discord.com/developers/applications), habilitá la instalación en servidores. Guardá el ID de aplicación y el token del bot en Configuración y pulsá **Registrar comandos de Discord**. Esta acción reemplaza los comandos globales anteriores con los de esta versión. Borrá la URL del campo **Interactions Endpoint URL** en **General Information** y guardá para que el bot reciba los comandos por su conexión directa. Con `worker` en ejecución y el token válido, Discord muestra al bot en línea y «Jugando a Clash Royale». Si preferís mantener la entrega HTTP, guardá la clave pública en Configuración y usá una URL HTTPS pública que llegue a `/integraciones/discord`. El líder obtiene un código en **Configurar conexiones** y ejecuta `/vincular` en Discord. El código vence en 15 minutos y admite un solo uso.
- **Telegram.** Creá el bot en BotFather con permiso para agregarse a grupos. Guardá el token y elegí **Habilitar invitación de Telegram** en Configuración para activar el botón público. Para recibir comandos y vincular grupos, configurá también el webhook. El líder genera su enlace de un uso desde **Configurar conexiones** y elige el grupo. Si Telegram solo agrega el bot, enviá en el grupo el comando `/vincular CÓDIGO` que muestra el panel.
- **WhatsApp.** El líder elige **Vincular por QR**, abre **Dispositivos vinculados** en su teléfono, escanea el QR y selecciona el grupo. Cada clan tiene una sesión separada. Este vínculo usa Baileys, un cliente de WhatsApp Web no oficial. Si un dispositivo queda listado tras cerrar la sesión con el puente desconectado, retiralo desde el teléfono.

Usá un número nuevo y dedicado para WhatsApp. El puente utiliza una integración no oficial. Después de vincularlo por QR y seleccionar el grupo, el líder puede cargar las normativas y el enlace en **Configurar conexiones → Registro de WhatsApp**.

En el chat con el bot, el alta tiene dos pasos.

1. **Elegí el clan.** Escribí «quiero entrar a un clan», enviá el nombre o usá `!ingresar #TAGDELCLAN`. El bot guarda la inscripción pendiente antes de pedir el perfil. Si estás buscando opciones, «recomendame un clan» muestra hasta tres clanes registrados. «Quiero otro» descarta el trámite pendiente y muestra otras opciones del chat o avisa si no hay.
2. **Registrá el perfil.** Mandá el tag de jugador que aparece debajo de tu nombre o usá `!registrar #TUTAG`. El bot comprueba en Clash Royale que ese perfil pertenece al clan que elegiste. Para distinguir un tag de jugador de uno de clan, podés usar `!registrar jugador #TUTAG`.

Al completar el registro, el bot envía en el mismo mensaje la confirmación, las normativas del clan y, al final, el enlace de su grupo de WhatsApp. Si falta el grupo o el enlace, el mensaje indica qué debe configurar el líder. Quienes ya están registrados pueden pedir el acceso con `!ingresar`. Si el líder habilitó el ingreso directo, ese comando intenta agregar al jugador. Dentro del grupo, los jugadores registrados pueden consultar las normativas con `!normas`.

Para migrar, escribí `!migrar`, elegí el clan de destino y mandá el tag del mismo perfil una vez que estés en el nuevo clan en Clash Royale. Si el clan usa otro número de bot, empezá el trámite en ese chat. `!baja` quita el registro de WhatsApp. El bot también desvincula al jugador al detectar su salida en una sincronización válida del plantel. Las estadísticas históricas quedan asociadas al tag.

### Actualizar una instalación en Windows

Descomprimí el ZIP y copiá su contenido sobre la carpeta de la instalación que ya usás. Conservá el `.env`, el nombre del proyecto Compose y sus volúmenes. Desde esa misma carpeta ejecutá:

```powershell
docker compose up -d --build --wait
```

El ZIP contiene el código de la aplicación. Las cuentas, los clanes, las credenciales y las sesiones existentes se conservan en los volúmenes y `.env` de tu instalación.

Para comprobar que el servicio web tiene el formato actualizado de mazos de WhatsApp, ejecutá desde la misma carpeta:

```powershell
docker compose exec -T web python -c "from pathlib import Path; print('Copiar mazo' in Path('/app/royale/decks.py').read_text(encoding='utf-8'))"
```

El resultado esperado es `True`. Probá con un comando de ranking nuevo en el grupo.

### Webhook de Telegram con el dominio en Caddy

Telegram admite HTTPS en los puertos públicos 443, 80, 88 y 8443. El enlace de invitación usa Telegram directamente y puede publicarse aunque la web principal de ClashBot esté en `:18080`. Para recibir comandos en ese caso, se puede usar el puerto 443 del dominio y enrutar las rutas de integración al mismo contenedor, manteniendo el resto del dominio para el portal. En el bloque de Caddy para el dominio principal, por ejemplo:

```caddyfile
clashbot.ejemplo.com {
    @bot_hooks path /integraciones/telegram /integraciones/discord /m/*
    handle @bot_hooks {
        reverse_proxy 127.0.0.1:18080
    }
    handle {
        reverse_proxy 127.0.0.1:18082
    }
}
```

Con esas rutas y el puerto público 443 accesibles, guardá `https://clashbot.ejemplo.com` como URL pública en Configuración y configurá el webhook. Si elegiste la entrega HTTP de Discord, usá la URL pública con la ruta `/integraciones/discord` en Discord Developer Portal.

### Registro abierto

Tocá **Crear cuenta**. Podés elegir usuario y contraseña o **Registrarme con Discord** si la conexión está configurada. En ambos casos ingresá el tag del clan y el de tu jugador. Encontrás el primero en la ficha del clan y el segundo debajo del nombre de tu perfil. El panel comprueba la pertenencia en Clash Royale y vincula un único clan a la cuenta. **Superadmin → Accesos al panel** asigna o cambia el rol de líder. El líder puede designar co‑líderes en **Configuración → Permisos del clan**. El lobby reúne la guía y el historial de actualizaciones. Las secciones del clan se abren desde el menú lateral.

Si el jugador cambia de clan, el inicio de sesión dirige a **Mi cuenta → Migración**. Se verifica el nuevo clan con el mismo tag de jugador. Las cuentas anteriores que todavía no vincularon un tag conservan una sola asignación existente y pueden vincularse desde **Mi cuenta**. Si hay una posible suplantación, **Superadmin → Revisión de identidad** permite suspender la cuenta, invalidar sus sesiones y desvincular el tag si corresponde.

### Login web con Discord

En **Superadmin → Credenciales y sincronización** guardá la URL pública HTTPS del panel, el ID de la aplicación y el **Client Secret de OAuth2**. En **Discord Developer Portal → OAuth2 → Redirects**, agregá `https://TU-DOMINIO/auth/discord/callback` usando exactamente la URL que muestra el panel. La redirección tiene que llegar al mismo sitio donde se inicia la sesión. Aparecerán **Entrar con Discord** y **Registrarme con Discord**. Si es tu primera vez con Discord, autorizá el acceso y completá los dos tags para entrar al lobby. Si ya tenés cuenta con contraseña, iniciá sesión y vinculá Discord desde **Mi cuenta**. Los usuarios registrados comienzan con permisos de jugador.

### Registro de jugadores y estructura de Discord

En Discord, usá `/registrar` con el tag de tu jugador. En Telegram, enviá `/registrar #TUTAG` por privado. En WhatsApp, enviá el tag por privado siguiendo la guía. Los vínculos existentes se conservan.

### Protección de formularios con Cloudflare Turnstile

1. Creá un widget de tipo **Managed** en **Cloudflare → Turnstile**. En hostnames agregá el dominio público, por ejemplo `clashbot.ejemplo.com`, sin protocolo, puerto ni ruta. El widget se puede usar con Caddy y un dominio DDNS.
2. En **Configuración → Cloudflare Turnstile**, ingresá el mismo dominio y pegá la **Site Key** y la **Secret Key**. Activá la protección de inicio de sesión y creación de cuentas según corresponda. Con cualquiera de las opciones activada, el acceso público con Discord también pasa por Turnstile para proteger la creación de cuentas por esa vía.
3. Guardá y probá desde una ventana privada mientras mantenés abierta tu sesión de configuración. La aplicación comprueba el token, el dominio y el formulario en el servidor. Una clave incorrecta o un fallo de Cloudflare impide continuar en los formularios protegidos.
4. Para recuperar el acceso desde el servidor, agregá `TURNSTILE_DISABLED=1` al archivo `.env` y ejecutá `docker compose up -d --force-recreate web`. Corregí las claves desde el panel. Después cambiá el valor a `0` y recreá nuevamente el servicio web para reanudar la protección.

### Sugerencias

- En **Configurar conexiones → Sugerencias del clan**, el propietario guarda el número de WhatsApp con código de país. El puente usa la sesión de WhatsApp vinculada al clan para entregar las sugerencias por privado.
- En **Configuración**, guardá el **ID del canal de Discord para sugerencias de ClashBot**. El bot necesita acceso al canal y permiso para enviar mensajes.
- Por WhatsApp o Telegram, abrí un chat privado y escribí «Sugerencia para el clan: organicemos más amistosos» o usá `!sugerencias_bot clan <texto>` en WhatsApp y `/sugerencias_bot clan <texto>` en Telegram. Usá `bot` como destino para sugerir cambios a ClashBot. En Discord usá `/sugerencias_bot` y elegí el destino. Las sugerencias de clan requieren un registro de jugador vigente.
- El mismo tag de jugador puede tener registros en varios servicios de un único clan. Cuando Clash Royale lo confirma en otro clan, los vínculos anteriores se retiran y los historiales quedan disponibles.

Después de actualizar, volvé a pulsar **Registrar comandos de Discord** y **Configurar webhook de Telegram** en **Configuración** para refrescar los menús. En cada servidor vinculado ejecutá `/crear-servidor confirmar: Sí`. La plantilla del clan incluye guía de registro, canales de rankings, canal de ganadores y categoría de Administración privada. El rol **Miembro** se asigna al registrarse en Discord si el rol del bot está por encima. Las bienvenidas, despedidas y el rol al ingresar se activan con **Server Members Intent** en Discord Developer Portal y `DISCORD_MEMBER_EVENTS=1` en el archivo `.env`. Los roles de gestión se asignan desde Discord.

### API keys de respaldo

En **Configuración → Credenciales y sincronización** se configura la clave principal y hasta ocho claves de respaldo, almacenadas cifradas. El sincronizador sigue funcionando si solo hay una clave. Si Supercell devuelve 401 o 403, aparta temporalmente la clave rechazada y prueba la siguiente dentro del mismo presupuesto de consultas. Las respuestas 429 y 503 activan una pausa compartida entre todas las claves y clanes, respetando `Retry-After` cuando está disponible.

Para usar la API directa, autorizá la IP pública de salida del servidor en cada clave. Varias claves en el mismo servidor comparten esa IP. La aplicación mantiene un único límite global, independientemente de cuántas claves cargues.

## Rankings

| Consulta | Qué se muestra |
| --- | --- |
| Copas semanales / mensuales | Suma de cambios positivos de copas por batalla de escalera. Una victoria de +30 y una derrota de −28 suman 30. |
| Río semanal / mensual | Cantidad de batallas del río, incluidos PvP, duelos y ataques a barco. Un duelo cuenta como una batalla. |
| Copas clásicas | Copas actuales del jugador. |
| Donaciones | Donaciones vigentes expuestas por Clash Royale. |
| Participación semanal y mensual | Puntos de actividad diaria por donaciones hechas, batallas del río y mazos de guerra. |
| Guerra actual | Fama y mazos usados aparecen en rankings separados de la actividad semanal y mensual. |

Las semanas empiezan los lunes y los meses el día 1 a las 00:00 de Uruguay. La vista se actualiza sola y permite cambiar el ranking y la fecha de corte. **Exportar ranking** descarga esa selección. **CSV de 12 meses** descarga el detalle de partidas para rankings por período o las capturas diarias para clásicos. Se conserva el histórico dentro de los últimos 12 meses calendario, inclusive la fecha límite. Empieza al primer registro del clan y no reconstruye actividad anterior a partir de totales.

La ronda de Supercell arranca cada cinco minutos. Cada clan requiere una consulta de plantel, una de guerra y una por jugador para las batallas. Con 10 clanes completos serían unas 520 consultas por ronda, repartidas por un límite global predeterminado de 3 por segundo y hasta 8 peticiones simultáneas. Si se agota el tiempo o se recibe un 429/503, se espacian o aplazan las lecturas, respetando `Retry-After` y dando prioridad en la próxima ronda a los jugadores con datos más viejos. El registro de partidas reciente es acotado en la API. Si una interrupción deja partidas fuera de esa ventana, el panel puede marcar cobertura incompleta cuando lo detecta. Las consultas de rankings en mensajería leen de la base. Los desafíos consultan el perfil en vivo y la sincronización del podio actualiza hasta 12 perfiles por ronda.

| Plataforma | Ejemplo |
| --- | --- |
| Discord | `/ranking tipo: Copas ganadas · semana` |
| Telegram | `/ranking copas semanal` o `/ranking rio mensual` |
| WhatsApp | `!ranking copas semanal` o `!ranking rio mensual` |

Las respuestas de mensajería muestran el top 15. El panel y el CSV incluyen todos los resultados registrados. En Discord, **`/crear-servidor confirmar: Sí`** crea las categorías Inicio, Comunidad, Clash Royale, Clan, Soporte y Voz con sus canales en español. Crea los roles de la plantilla, distingue al sublíder y reutiliza los canales y roles existentes que coinciden en nombre y tipo. El bot solo crea la estructura al recibir el comando de una persona con permiso de administrar el servidor. Los roles nuevos se crean sin privilegios globales. La plantilla asigna permisos específicos en sus canales.

Para volver a probar desde cero, ejecutá **`/eliminar-canales confirmar: Sí`** desde un canal de texto que hayas creado a mano. El borrado de los canales y sus mensajes es definitivo. El comando identifica los canales del bot por ID y conserva los canales y roles creados a mano. Si una categoría del bot contiene canales que se deben conservar, también conserva la categoría. Para identificar canales creados por esta misma aplicación antes de la actualización, el bot necesita **Ver el registro de auditoría** y una entrada de creación todavía disponible en Discord (45 días). Después podés volver a ejecutar `/crear-servidor confirmar: Sí`.

## Consultas con IA

1. Entrá a **Configuración → Consumo y límites de IA**. Elegí **Groq** (GPT-OSS 20B), **Gemini** (Gemini 3.1 Flash-Lite) o **DeepSeek** (DeepSeek Flash), y guardá la clave del proveedor elegido. Podés guardar las tres claves y cambiar de proveedor desde el panel. Los clanes heredan el proveedor general y sus respaldos salvo que les asignes un plan propio.
2. Para usar el plan gratuito, creá una clave en [Groq Console](https://console.groq.com/keys) o [Google AI Studio](https://aistudio.google.com/api-keys) con una cuenta o proyecto del plan gratuito. El bot registra consultas y tokens. Si tu cuenta tiene facturación activa, marcá la casilla correspondiente para controlar el costo estimado. En [DeepSeek](https://platform.deepseek.com/) el uso se mide a tarifa de referencia. El presupuesto mensual para planes pagos arranca en US$2.
3. Habilitá la IA en el clan que quieras probar. El panel propone 100 consultas diarias por clan y 10 por cuenta. Los límites comparten el consumo de los tres proveedores y se reinician a medianoche en Uruguay.
4. Probá «¿Me puedo sumar al clan?» en el chat con el bot de WhatsApp. Para Telegram, probá `/preguntar ¿quién ganó más copas esta semana?` en el grupo vinculado. En Telegram, pulsá **Configurar webhook de Telegram** si querés mostrar el comando en el menú.

La IA de WhatsApp funciona en el chat con el bot para elegir clan, completar el registro de perfil, migrar o pedir la baja. El modelo recibe la frase, el paso confirmado, el número de clanes registrados, las opciones habilitadas para inscribirse por ese número y hasta seis intercambios en memoria durante 30 minutos. Preguntas como «¿nombre o tag?» se contestan según el paso actual. Mencionar un clan en una pregunta no equivale a elegirlo. El bot reemplaza enlaces, teléfonos, correos, tags y patrones de credenciales. De sus propias respuestas comparte un resumen sin invitaciones ni normativas. El código comprueba el clan, el perfil y los permisos.

En el grupo de WhatsApp, los rankings se consultan con comandos como `!ranking copas semanal`. `!ayuda` muestra la lista. El grupo funciona sin consultas al modelo. En Telegram, la IA usa un vocabulario acotado y trabaja con el mensaje actual. Incluí tu tag de Clash Royale para consultar tu participación en Telegram.

### Plan de IA y claves propias
- **Plan general.** Seleccioná un proveedor principal y, si querés cambio automático, agregá hasta dos respaldos generales en orden. La opción de pausa general detiene todas las consultas a proveedores.
- **Plan por clan.** En **Configuración → Consumo y límites de IA → Consumo y plan por clan**, elegí heredar, usar un proveedor fijo o activar el cambio automático. Cada ruta permite usar una clave general o una propia del clan. Una ruta con clave propia no toma una clave general salvo que la hayas puesto como respaldo.
- **Claves exclusivas.** Solo el superadministrador puede cargar, reemplazar o quitar las claves asignadas a cada clan desde **Configuración → Consumo y límites de IA → Consumo y plan por clan → Claves del clan**. Se guardan cifradas. Si un clan aporta una clave, el superadministrador la carga y asigna a su plan. El consumo corresponde a la cuenta asociada a esa clave y el panel registra consultas y tokens.
- **Modalidad paga.** Podés asignar una ruta general con facturación, límite diario y tope mensual en dólares para ese clan. El tope del clan se aplica además del presupuesto general. La activación del plan se puede gestionar manualmente. El panel estima el consumo y no procesa cobros a los clanes.
- **Cuota o saldo agotado.** En automático, HTTP 402 o 429 permite pasar al siguiente proveedor configurado. La pausa por credencial usa `Retry-After` en segundos cuando viene informado. Una consulta cuenta una sola vez aunque cambie de proveedor. Los errores de credenciales y las respuestas de cobro incierto se conservan en el historial y no disparan otro intento automático.

### Contextos de WhatsApp
| Consulta | Respuesta |
| --- | --- |
| Saludo o guía inicial de ingreso | Pide el nombre o tag del clan que la persona elija y explica dónde encontrarlo. |
| Recomendación o alternativas de clan | Sugiere clanes del registro global. Si solo hay uno registrado, explica que ClashBot puede trabajar con cualquier clan de Clash Royale y que el registro actual tiene uno. |
| Disponibilidad de un clan y diferencia entre nombre, tag de clan y tag de jugador | Aclara el dato que corresponde y espera la elección explícita. |
| Dónde encuentro el tag, qué paso sigue o si ya quedé inscripto | Distingue entre elegir clan, registro pendiente y perfil vinculado. |
| Acceso al grupo y normativas | Al terminar el registro verificado, envía las normas y deja el enlace al final. En las consultas posteriores, comprueba el clan y los permisos. |
| Migración, cambio de número, baja o cancelación | Distingue los trámites. `!cancelar` descarta una inscripción pendiente y `!baja` quita un vínculo. |
| Rankings, actividad o mensajes fuera del tema | Indica el grupo para los rankings. Ante otros temas propone el siguiente paso de ingreso, perfil, migración o baja. |
| Audio, imagen o adjunto | Interpreta el texto que acompaña al archivo. Si viene sin texto, pide que la consulta se escriba. |

El panel muestra el consumo por proveedor y las últimas 30 consultas según los filtros. Podés ordenar clanes y cuentas por tokens o costo, fijar un límite individual, bloquear una cuenta con un límite de 0 y pausar las consultas desde el selector. El costo en el panel es estimado. Las consultas pagas con consumo pendiente mantienen una reserva. El cambio de mes se calcula con la hora de Uruguay. El uso se conserva durante un año y se registra con alias cuando está disponible e identificadores protegidos por hash. Una persona que usa dos plataformas figura como dos cuentas.

## Respaldos e historial

- En **Historial del clan**, líderes y sublíderes pueden descargar los últimos 12 meses disponibles del clan en un archivo SQLite. Incluye capturas diarias, batallas, mazos observados y participación. Excluye cuentas, configuración, credenciales, registros de WhatsApp, teléfonos e identificadores de contacto. El panel recomienda descargarlo cuando algún registro vaya a quedar fuera del plazo en los próximos 30 días.
- En **Configuración → Respaldo completo del sistema**, podés descargar una copia consistente de toda la base SQLite. Incluye cuentas, credenciales almacenadas e identificadores de WhatsApp protegidos por hash. Guardá ese archivo en privado.
- La limpieza del historial es automática. Los datos borrados por versiones anteriores siguen siendo recuperables únicamente si conservás una copia de ese período. El archivo del clan es un historial para consultar, mientras que la copia completa sirve para restaurar el sistema con el mismo `APP_SECRET`.

## Datos, actualización y referencias

Este despliegue abre una base nueva. La edición anterior TypeScript conserva sus servicios y su base MariaDB. Si usabas esa edición, mantené sus copias de seguridad y cargá los clanes y accesos en el nuevo panel. El registro anterior de puntos, ausencias y otros comandos heredados sigue disponible en la edición anterior. Guardá aparte las sesiones de WhatsApp del volumen `whatsapp-data` y el archivo `.env`. Conservá `APP_SECRET` para poder leer las credenciales almacenadas en un respaldo.

El diseño toma como referencia las consultas de clanes, donaciones y guerra de [Clan-Info](https://github.com/Adiar1/Clan-Info) y [clash-royale-discord-bot](https://github.com/HZooly/clash-royale-discord-bot). El despliegue usa la [API oficial de Supercell](https://developer.clashroyale.com/) y un puente separado para WhatsApp, siguiendo la separación de sesiones por clan del proyecto original.

```bash
python -m unittest discover -s tests -v
node --check bridge/index.mjs
```

## Fondo del panel

El login, el registro y el panel de clan comparten el fondo de Clash Royale y el estilo de Arena de clan. Las ilustraciones están incluidas en los archivos estáticos.

### Participación semanal y mensual

Cada día suma 1 punto por donación hecha, hasta 20 puntos de donaciones, 3 por batalla del río y 5 por mazo usado. Usar al menos un mazo da 5 puntos extra por día. En un día de guerra observado sin mazos no se suman puntos de mazos ni de bono. Los días sin datos de guerra se excluyen de ese recuento. El detalle del CSV histórico muestra los datos y los puntos de cada día.

La recopilación de donaciones y mazos empieza con esta versión. El historial de batallas del río que el bot ya tenga guardado se aprovecha para el puntaje. Los cambios en los contadores de donaciones y mazos se atribuyen al día de la sincronización en Uruguay.

- Discord: registrá de nuevo los comandos desde **Configuración** y ejecutá `/crear-servidor confirmar: Sí` en cada servidor vinculado. El bot crea las categorías **Copas**, **Guerra** y **Actividad** con un canal por clasificación. Dentro de `#participacion-semanal` o `#participacion-mensual` escribí `/ranking`. Al consultar desde otro canal, el bot indica dónde va la consulta.
- Telegram: `/ranking participacion semanal` o `/ranking participacion mensual`. Volvé a configurar el webhook desde Configuración para que `/participacion` aparezca en el menú.
- WhatsApp: `!ranking participacion semanal` o `!ranking participacion mensual`.

### Misiones diarias del clan

El líder puede abrir **Lobby → Misiones diarias**, activar las misiones, seleccionar los destinos y guardar. Telegram y WhatsApp usan los grupos ya vinculados. En Discord se ingresa el ID de un canal de texto del servidor vinculado donde el bot puede ver y enviar mensajes. En **Próxima misión**, elegí **Misión fija** para usar un desafío específico o **Misión aleatoria** para sortear entre los desafíos marcados. La elección se repite cada día hasta que la cambies. Los cambios de selección, meta o bono se aplican a la próxima misión que se abra.

- Para delegar una apertura, el líder elige una fecha y una misión en **Misiones indicadas**. El co‑líder autorizado entra en Misiones desde el menú y pulsa **Ejecutar misión** en la fecha asignada, a partir de las 08:00 de Uruguay. Las misiones de guerra esperan actividad registrada del día. El bot reserva esa fecha para la apertura manual y aplica la rotación automática en las fechas sin indicación. El líder puede cancelar una indicación pendiente. El sistema registra quién indicó, canceló o ejecutó la misión.
- Hay 16 misiones precargadas, con objetivos de donaciones, copas ganadas, guerra y combinaciones. Abrí cada tarjeta para ver el paso a paso. El aviso de apertura incluye las instrucciones, la meta grupal y el bono para cada jugador que cumpla. El bot toma la actividad sincronizada del juego desde la medianoche de Uruguay. Las misiones de guerra entran en la rotación si ya se observó guerra ese día.
- La configuración inicial pide que cumplan 3 jugadores y da 10 puntos base a cada jugador que cumpla. Al llegar a la meta grupal, se agrega un 20% por objetivo completo equivalente, con redondeo hacia arriba y un máximo del 100%. En misiones mixtas cuenta el objetivo menos avanzado. Los puntos se suman una sola vez a los rankings de **Participación** para la fecha de la misión.
- Se publica desde las 08:00 con la lista de quienes ya cumplieron. Hay avisos de cambios desde las 14:00 y las 21:00, y un cierre al día siguiente si hay novedades o hubo participantes sin que el clan alcanzara la meta. Horarios de Uruguay.
- La instalación comienza con las misiones desactivadas para cada clan. El servicio de sincronización y el bot de cada plataforma deben estar operativos para publicar.

### Publicar ganadores y seguir la actividad

En **Avisos del clan**, elegí qué rankings publicar y los destinos vinculados de Discord, Telegram y WhatsApp. Podés publicar inmediatamente para la fecha elegida o activar los cierres. Los avisos semanales y mensuales empiezan a enviarse a las 08:00 del día siguiente, hora de Uruguay. Las clasificaciones de corte actual están disponibles para publicación manual.

Cada aviso incluye hasta tres jugadores con puntaje y su mazo más usado en las batallas registradas del período. En Río incluye hasta cuatro mazos por jugador, ordenados por frecuencia. En copas se consideran las partidas de escalera. Si el historial carece de partidas o cartas para ese jugador, el bot lo indica. Los datos se amplían a medida que el sincronizador observa partidas.

La participación semanal y mensual se refresca cada hora con una sincronización disponible. La semana va de lunes a domingo. El plantel muestra la última actividad disponible y el tiempo estimado de juego en la semana y el mes. La estimación aplica tres minutos por ronda observada, y no mide el tiempo con la aplicación abierta. Los tiempos empiezan con el historial observado por esta versión. En **Avisos del clan** podés ajustar el umbral de inactividad (7 días por defecto) y seleccionar un canal privado de Administración en Discord. Se avisa una vez por cada período de inactividad observado.

Los flujos de registro habituales funcionan aunque el proveedor de IA no esté disponible. Con la IA habilitada para el clan, el proveedor también puede identificar solicitudes de registro ambiguas dentro del tema del bot.


### Nombres de cartas en español

Los mazos de la web y los mensajes de Discord, Telegram y WhatsApp usan el nombre en español asociado al ID de cada carta. Esto incluye los históricos que ya tengan ese ID. El catálogo inicial incluye traducciones de [RoyaleAPI](https://royaleapi.github.io/cr-api-data/) y se actualiza en segundo plano junto con las imágenes y las cartas que devuelve Supercell. Las cartas sin traducción disponible muestran su nombre original.

En **Configuración → Nombres de cartas** podés buscar por nombre o ID, ver la imagen y guardar una corrección para cada carta. **Restaurar automático** vuelve al nombre del catálogo. Las correcciones se conservan al actualizar los catálogos.


### Panel del clan

Al abrir un clan, **Resumen** muestra sus indicadores y los aportes registrados por día y por jugador. Podés cambiar entre copas ganadas, batallas del río y participación, y alternar entre semana y mes. Desde el menú lateral podés abrir **Rankings** o **Plantel**. Los mazos disponibles se abren desde el podio con los nombres y las imágenes del catálogo.


### Baja y mazos por WhatsApp

Escribí `!baja` en el chat con el bot para quitar tu registro de WhatsApp. «Quiero darme de baja» te muestra cómo confirmarlo. Si tenés varios registros con el mismo bot, agregá el tag del clan, por ejemplo `!baja #28P8RQUY`. Después podés iniciar otro registro con `!registrar`. La baja conserva tus estadísticas de juego.

En los rankings y avisos de WhatsApp, cada mazo del podio muestra los nombres de sus ocho cartas en español según el catálogo. En la línea de abajo aparece **Copiar mazo** con su enlace. Si guardaste la **URL pública HTTPS** de ClashBot en Configuración, el enlace corto abre la vista de las cartas y el botón para copiar el mazo al juego desde el móvil. El dominio tiene que servir `/m/*`. Si falta la URL pública, WhatsApp muestra el enlace directo de Clash Royale.


## Premios del clan

Entrá a **Premios** como líder, Superadmin o co‑líder con permiso para gestionar avisos y premios. Creá una regla por anuncio y elegí:

- Ranking semanal o mensual de actividad, copas o río.
- Hasta diez puestos y puntaje mínimo. Usá 0 si no querés exigir un mínimo.
- Encabezado, línea por ganador, distinción por puesto, cierre y texto opcional para un período sin ganadores.
- Grupo vinculado de WhatsApp o Telegram y canal de texto de Discord del propio servidor.
- Publicación manual del premio guardado o publicación automática en los dos primeros días después del cierre, a partir de la hora elegida de Uruguay.

La vista previa usa el cierre seleccionado y no envía mensajes. La publicación se registra una vez por regla y fecha de corte. Los avisos quedan en cola, y la pantalla muestra los destinos confirmados. El bot de Discord permite consultar las cartas de un jugador con **/mazos**. Usá **Superadmin → Vincular Discord / Registrar comandos** para volver a registrar los comandos si el servidor todavía no muestra **/mazos**.

Consultá el [registro de cambios](CAMBIOS.md) antes de actualizar una instalación.

### Seguir un torneo de jugadores

1. En **Torneos**, copiá el tag de Clash Royale y elegí zona horaria, fecha y hora de inicio y cierre. Por ejemplo, `America/Montevideo`. ClashBot consulta cada 60 segundos según la disponibilidad de la API, solo durante esa ventana.
2. Elegí Discord si querés que el bot cree los canales de seguimiento e historial. El servidor debe estar vinculado y el bot debe poder gestionar canales, leer el historial y publicar. Ambos canales son de solo lectura para los miembros con los permisos habituales del servidor.
3. Elegí **Generar enlace público**. Necesitás la **URL pública HTTPS** configurada. Cualquiera que tenga ese enlace puede ver la tabla sin cuenta. Desde el mismo panel se puede retirar.
4. En los grupos vinculados usá `!torneo` en WhatsApp o `/torneo` en Telegram. Agregá el tag si querés ver un seguimiento en particular.

Programá el cierre con margen para que la API alcance a publicar el resultado oficial. Si el horario termina primero, el historial conserva la última tabla registrada. La página muestra cuándo fue leída. Los datos de torneos, sus enlaces y el historial de copas se guardan en el volumen SQLite existente. Al instalar la actualización, reconstruí web y worker desde la misma carpeta de Compose.
