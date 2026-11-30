# Cambios de ClashBot

## 29 de noviembre de 2026

- Rankings usa botones para elegir el tipo y el período. Las clasificaciones clásicas tienen botones propios.

- Rankings agrupa los tipos, el período y la fecha de corte en una barra que se adapta a pantallas angostas. Las descargas y la configuración de puntos quedan en el encabezado.

## 28 de noviembre de 2026

### Marca, guía comunitaria y avisos

- La interfaz usa la marca ClashBot. Los ejemplos de configuración y registro usan datos genéricos.
- Se recuperaron las tarjetas detalladas de la vista previa de Arena y el historial desplegable. Los enlaces de la guía respetan los permisos de cada cuenta.
- El lobby y su historial muestran funciones de la comunidad. La administración global se abre desde el menú privado con el rol Superadmin.
- Avisos muestra «Publicaciones e inactividad» junto a «Vista previa de avisos». Cada plataforma tiene un control de inactividad y se puede previsualizar el umbral sin publicar. Se conservan los destinos de rankings, cierres automáticos, fecha de corte, publicación manual y envíos recientes.
- Misiones recupera las pestañas de hoy, configuración e indicaciones por fecha. Configuración del clan reúne Permisos y Canales y mensajes. Los líderes pueden revisar mazos por jugador en Discord y el podio de WhatsApp, con datos del clan.
- Actividad muestra totales del día y los filtros por jugador. Guerra del río muestra clasificación y actividad en tarjetas. Rankings incorpora donaciones semanales y mensuales calculadas con los registros diarios. El selector del resumen permite navegar por mes.
- Mi cuenta muestra los datos del perfil y la migración en tarjetas. El registro del clan y su vista previa dejan las operaciones globales en el ámbito de Superadmin.

### Registro con Discord y diseño de Arena en el panel

- Crear cuenta ofrece registro con usuario y contraseña o con Discord. Ambos piden el tag del clan y el del jugador y validan la pertenencia en Clash Royale.
- Discord autoriza primero y después vuelve al formulario de los tags. Una cuenta nueva se crea al validar los tags. Las cuentas de Discord que quedaron pendientes pueden completar su registro con la misma cuenta.
- El panel web usa los fondos de Arena y del río, el menú de iconos desplegable, tarjetas de estadísticas, la gráfica de línea interactiva de 14 días, el selector de fecha emergente y el ranking de inicio personalizable.
- El lobby muestra la guía por categorías y el historial desplegable. Se accede a las secciones del clan desde el menú lateral. Los accesos a la clasificación y la actividad quedan alineados en Guerra del río.

### Acceso y panel web

- Login, registro y pantallas del clan con el estilo de Arena de clan, navegación lateral compacta y opción de desplegarla en celular.
- El lobby muestra la guía por secciones y el historial. El registro vincula automáticamente un clan a la cuenta.
- El registro solicita tag del clan y del jugador. El login comprueba la pertenencia de las cuentas vinculadas. Una salida confirmada dirige a Migración y restringe el panel. Una falla de la API permite reintentar desde Mi cuenta.
- Migración al nuevo clan con el mismo tag de jugador. Los roles del clan anterior se eliminan al confirmar el cambio y se conserva el historial estadístico.

### Accesos y revisión de identidad

- Líder y Co‑líder son los roles de gestión del clan. El líder puede definir permisos generales, individuales y de sus co‑líderes. El Superadmin puede asignar, cambiar o revocar los roles por clan.
- Revisión de identidad para suspender o rehabilitar cuentas, invalidar sesiones anteriores y, si corresponde, desvincular el tag y retirar los roles. Las operaciones quedan en la auditoría del clan.
- Registro del clan filtrable por fecha, usuario y rol. Las entradas antiguas sin rol guardado se identifican en el filtro como «Sin rol registrado».

### Actividad, rankings, mazos y avisos

- Gráfica interactiva de los últimos 14 días, selector de fecha y enlace al detalle de jugadores. Actividad filtra por fecha, nombre o tag, estado, métrica y mínimo.
- Ranking de inicio personalizable en el navegador, con Participación semanal como opción inicial. El ranking completo muestra los puntos por donaciones, batallas, mazos y misiones.
- Configuración de puntos con vigencia desde la fecha de cambio. Se puntúa por mazo de guerra usado. El historial conserva el cálculo vigente en cada fecha, incluido el bono anterior cuando corresponde.
- Avance por jugador en la misión del día y clasificación de la guerra del río cuando la API entrega los datos.
- Mazos por integrante en la web y mediante /mazos en Discord. Las cartas muestran imagen cuando está disponible en el catálogo. WhatsApp muestra el mazo principal de cada uno de los tres primeros.
- Avisos de inactividad independientes para Discord, Telegram y WhatsApp. WhatsApp puede mencionar a un jugador vinculado que sigue en el grupo. Para el resto usa el nombre.

### Premios

- Reglas por clan con ranking semanal o mensual, cantidad de ganadores y puntaje mínimo configurable.
- Encabezado, línea por ganador, premio por puesto, cierre, mensaje sin ganadores y variables de jugador, clan, ranking y período.
- Vista previa, publicación manual o programada al cierre y destinos independientes. Se registra una sola publicación por regla y cierre.

### Compatibilidad y actualización

- IA general y por clan, proveedores, límites, respaldos y catálogo de cartas se mantienen en Superadmin.
- Conservá el archivo .env, APP_SECRET y los volúmenes de Docker. La actualización agrega tablas y campos a SQLite.
- Los usuarios anteriores que aún no vincularon un tag pueden hacerlo en Mi cuenta. El panel utiliza una única asignación existente mientras completan el vínculo.

## 2026-11-30 · Torneos, resumen y usabilidad

- Seguimiento de torneos de jugadores por tag y por ventana horaria IANA. El worker reutiliza el limitador de Supercell y guarda una tabla por seguimiento. El panel público, WhatsApp y Telegram leen esa tabla. El enlace se genera y retira por torneo desde el panel.
- Discord crea `torneos-en-vivo` e `historial-de-torneos` con los mismos permisos de lectura. La tabla reemplaza el mensaje anterior del bot y el resultado archivado distingue el fin confirmado de la última lectura de la ventana.
- Nuevas gráficas de integrantes y copas oficiales del clan, con puesto local y global cuando está disponible. Calendario compacto, filtros alineados, explicaciones de columnas y configuración guiada de premios.

### Premios en el lobby

- El lobby muestra los resultados recientes publicados del clan activo y ofrece acceso directo a la gestión a quienes tienen permiso de Avisos.

### Verificación de registro y recuperación de cuenta

- El registro comprueba cuatro cartas aleatorias en el mazo activo mediante el perfil de Supercell y abre Mi cuenta al terminar.
- El login incorpora recuperación por Discord o WhatsApp y un enlace al Discord del proyecto configurable por superadmin. La sesión web se cierra tras cinco minutos sin interacción.

### Ajustes de interfaz y despliegue

- Se alinean los enlaces de acceso, se agrupan los rankings en dos filas, vuelven las ayudas discretas y Premios aparece como tarjeta del lobby.
- Las misiones guardadas con entradas de catálogo antiguas conservan sus registros y ya no impiden abrir la pantalla. El mismo paquete ofrece un arranque de Python para Bot-Hosting.net.

- Configuración del clan incorpora designación de veteranos y permisos individuales por rol. El lobby muestra las misiones indicadas y las invitaciones configuradas.
- Los comandos de registro abren el registro web. WhatsApp confirma el número desde Mi cuenta mediante un código temporal.
- La vinculación de Discord abre OAuth automáticamente y muestra los datos de configuración necesarios.

### Grupo administrado de WhatsApp

- Al conectar el QR de un clan sin grupo, el puente crea un grupo y guarda su ID para reutilizarlo tras una reconexión.
- Canales y mensajes permite guardar descripción y foto JPG o PNG del grupo. Los líderes y co‑líderes con teléfono verificado se promueven cuando ya están en el grupo.
- El puente avisa por privado a los integrantes sin registro completo. SQLite conserva la hora del primer aviso confirmado. Pasados 30 minutos se revisan de nuevo el registro y el padrón antes de retirar a la persona.
