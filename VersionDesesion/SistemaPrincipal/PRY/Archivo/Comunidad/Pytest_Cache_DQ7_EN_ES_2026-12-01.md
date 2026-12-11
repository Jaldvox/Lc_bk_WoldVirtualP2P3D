# Pytest Cache Configuration — DQ-7
# Configuración de caché de Pytest — DQ-7

**Date / Fecha:** 2026-12-01  
**Related issue / Incidencia relacionada:** #177 (DQ-7)  
**Related pull request / Pull request relacionado:** #179

## English

### Purpose

This record documents the focused DQ-7 remediation: keeping pytest's cache
directory inside the source tree so ordinary test runs can use pytest's default
cache provider.

### Configuration and behavior

The canonical configuration remains
`TLLDCD/src/STM_HRTS/utils/add_utils/pytest.ini`. Its `cache_dir` resolves from
the pytest root (`TLLDCD/src`) to
`STM_HRTS/utils/add_utils/STM_HRTS/.pytest_cache`.

The path is relative and contains no `..` segments. Therefore cache artifacts
stay below `src/`, pytest no longer treats them as escaping the configured cache
directory, and callers do not need `-p no:cacheprovider` for this error.

`herramientas.comando_pytest()` still fixes `--rootdir` to `TLLDCD/src` and
passes the canonical configuration with `-c`; `testpaths = tests` and
`pythonpath = .` retain their existing meaning.

### Regression coverage and scope

`tests/STM_test2/test_regresion.py` reads the configuration and verifies that
`cache_dir` is relative, has no parent-directory segment, and resolves inside
`TLLDCD/src`. This change addresses only DQ-7; it does not alter other items in
#177, test selection, or application-data storage.

## Español

### Propósito

Este registro documenta la corrección acotada de DQ-7: mantener el directorio
de caché de pytest dentro del árbol de fuentes para que las pruebas normales
puedan usar el proveedor de caché predeterminado de pytest.

### Configuración y comportamiento

La configuración canónica sigue siendo
`TLLDCD/src/STM_HRTS/utils/add_utils/pytest.ini`. Su `cache_dir` se resuelve
desde la raíz de pytest (`TLLDCD/src`) como
`STM_HRTS/utils/add_utils/STM_HRTS/.pytest_cache`.

La ruta es relativa y no contiene segmentos `..`. Por ello los artefactos de
caché permanecen bajo `src/`, pytest deja de interpretarlos como una salida del
directorio configurado y no hace falta `-p no:cacheprovider` para este error.

`herramientas.comando_pytest()` conserva `--rootdir` en `TLLDCD/src` y pasa la
configuración canónica con `-c`; `testpaths = tests` y `pythonpath = .`
mantienen su significado actual.

### Cobertura de regresión y alcance

`tests/STM_test2/test_regresion.py` lee la configuración y verifica que
`cache_dir` sea relativa, no tenga segmentos de directorio padre y se resuelva
dentro de `TLLDCD/src`. Este cambio solo resuelve DQ-7; no modifica otros
elementos de #177, la selección de pruebas ni los datos de aplicación.
