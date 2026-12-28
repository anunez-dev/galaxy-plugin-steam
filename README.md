![Steam para GOG Galaxy](.github/banner.svg)

<div align="center">

Tu biblioteca de Steam en GOG Galaxy 2.1 o posterior.

[![Descargar la última versión](https://img.shields.io/github/v/release/anunez-dev/galaxy-plugin-steam?style=for-the-badge&label=Descargar&color=1f7ab8)](https://github.com/anunez-dev/galaxy-plugin-steam/releases/latest)

![Windows](https://img.shields.io/badge/Windows-64%20bits-444?style=flat-square) [![Licencia MIT](https://img.shields.io/badge/licencia-MIT-444?style=flat-square)](LICENSE)

</div>

## Qué hace

- Muestra tus juegos y sus DLC, con los logros y el tiempo de juego.
- Detecta los juegos instalados.
- Instala, abre y desinstala a través de Steam.
- Funciona con bibliotecas muy grandes.

## Qué mejora

Versión no oficial, basada en la [2.1.12 de melcom](https://github.com/melcom-creations/galaxy-integration-steam):

- La sesión se recupera sola cuando se corta la conexión.
- El inicio de sesión ya no falla al confirmar en el móvil antes de tiempo.
- Los productos retirados u ocultos no retrasan la carga.
- La importación de amigos, colecciones y tiempo de juego no se queda colgada.

La lista completa está en [CHANGELOG.md](CHANGELOG.md).

## Instalar

1. Cierra GOG Galaxy, también en la bandeja del sistema.
2. Descarga el ZIP y extráelo entero.
3. Abre `Instalar.cmd`. La versión anterior se guarda en Documentos.
4. Abre Steam y después GOG Galaxy, conecta la integración y sincroniza.

<details>
<summary>Instalar a mano</summary>

En lugar del paso 3, copia la carpeta del plugin que hay en el ZIP a esta ruta, sustituyendo la anterior:

```text
%localappdata%\GOG.com\Galaxy\plugins\installed\steam_ca27391f-2675-49b1-92c0-896d43afa4f8
```

No dejes copias dentro de `installed`: Galaxy carga todas las carpetas que encuentra.

</details>

> [!NOTE]
> Los nombres e iconos de los logros los pone GOG. Los de un juego o DLC reciente pueden tardar en verse.


## Si algo falla

Reinicia Steam y GOG Galaxy, y sincroniza una vez. Si no se arregla, [abre una incidencia](https://github.com/anunez-dev/galaxy-plugin-steam/issues) y cuenta qué pasos seguiste. El registro del plugin puede contener datos de tu cuenta, así que revísalo antes de compartirlo:

```text
%programdata%\GOG.com\Galaxy\logs\plugin-steam-ca27391f-2675-49b1-92c0-896d43afa4f8.log
```

## Créditos

Integración original: [Friends of Galaxy](https://github.com/FriendsOfGalaxy/galaxy-integration-steam), con el inicio de sesión de [ABaumher](https://github.com/ABaumher). Usa ideas y código de [SteamKit](https://github.com/SteamRE/SteamKit) y [ValvePython/steam](https://github.com/ValvePython/steam). Adaptación a 64 bits y mantenimiento: [melcom](https://github.com/melcom-creations), a quien puedes [invitar a un café](https://paypal.me/melcom2630).

Proyecto sin relación con GOG ni con Valve. Licencia [MIT](LICENSE).
