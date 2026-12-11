from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import HTMLResponse
from app.security import get_admin_user
from app.models import Usuario
import os

router = APIRouter(prefix="/api/docs", tags=["docs"])

DOCS_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@router.get("/integracion", response_class=HTMLResponse)
def ver_manual_integracion():
    """Sirve el Manual Técnico de Integración (con consola de pruebas interactiva) en el navegador."""
    candidates = [
        os.path.join(DOCS_DIR, "MANUAL_INTEGRACION_DESARROLLADORES.html"),
        os.path.join(os.path.dirname(DOCS_DIR), "MANUAL_INTEGRACION_DESARROLLADORES.html"),
    ]
    for path in candidates:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read())
    raise HTTPException(404, "Manual de integración no encontrado en el servidor")

@router.get("/download/{filename}")
def download_manual(
    filename: str,
    usuario: Usuario = Depends(get_admin_user)
):
    """Permite descargar los manuales del sistema (SuperAdmin)."""
    if usuario.rol != "superadmin":
        raise HTTPException(403, "Acceso denegado")
    
    # Validar archivos permitidos para evitar Path Traversal
    allowed = {
        "MANUAL_USUARIO.md": "text/markdown",
        "MANUAL_TECNICO.md": "text/markdown",
        "MANUAL_USUARIO.html": "text/html; charset=utf-8",
        "CONTRATO_INTEGRACION_API.md": "text/markdown",
        "MANUAL_INTEGRACION_DESARROLLADORES.html": "text/html; charset=utf-8",
    }
    if filename not in allowed:
        raise HTTPException(400, "Archivo no permitido")
    
    path = os.path.join(DOCS_DIR, filename)
    if not os.path.exists(path):
        raise HTTPException(404, "Archivo no encontrado en el servidor")
    
    with open(path, "rb") as f:
        content = f.read()
    
    return Response(
        content=content,
        media_type=allowed[filename],
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )
