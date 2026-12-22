from datetime import date, datetime, time, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from clasificador import clasificar
from database import get_db
from models import Cita, Recurso, Triaje
from schemas import CitaCreate, CitaOut


router = APIRouter(prefix="/citas", tags=["citas"])

ZONA_CLINICA = timezone(timedelta(hours=-6))


@router.post("", status_code=201, response_model=CitaOut)
def crear_cita(datos: CitaCreate, db: Session = Depends(get_db)):
    urgencia = clasificar(
        datos.triaje.motivo,
        es_nino=datos.triaje.es_nino,
        hipertenso=datos.triaje.hipertenso,
        diabetico=datos.triaje.diabetico,
    )
    cita = Cita(
        recurso_id=datos.recurso_id,
        usuario_id=datos.usuario_id,
        periodo=Range(datos.inicio, datos.fin),
    )
    try:
        db.add(cita)
        db.flush()
        triaje = Triaje(
            cita_id=cita.id,
            motivo=datos.triaje.motivo,
            urgencia=urgencia,
            es_nino=datos.triaje.es_nino,
            hipertenso=datos.triaje.hipertenso,
            diabetico=datos.triaje.diabetico,
        )
        db.add(triaje)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        codigo = e.orig.pgcode
        if codigo == "23P01":
            raise HTTPException(
                status_code=409,
                detail="Ese horario ya esta ocupado en este consultorio",
            )
        if codigo == "23503":
            raise HTTPException(
                status_code=422,
                detail="El consultorio o el paciente no existe",
            )
        if codigo == "23514":
            raise HTTPException(
                status_code=422,
                detail=f"Valor no permitido ({e.orig.diag.constraint_name})",
            )
        raise
    db.refresh(cita)
    db.refresh(triaje)
    return CitaOut.desde_cita(cita, triaje)


@router.patch(
    "/{cita_id}/cancelar",
    response_model=CitaOut,
    responses={
        404: {"description": "La cita no existe"},
        409: {"description": "La cita ya fue atendida o no asistió; no se puede cancelar"},
    },
)
def cancelar_cita(cita_id: int, db: Session = Depends(get_db)):
    cita = db.get(Cita, cita_id)
    if cita is None:
        raise HTTPException(status_code=404, detail="La cita no existe")
    if cita.estado in ("atendida", "no_asistio"):
        raise HTTPException(
            status_code=409,
            detail=f"No se puede cancelar una cita en estado '{cita.estado}'",
        )
    if cita.estado == "reservada":
        cita.estado = "cancelada"
        db.commit()
        db.refresh(cita)
    triaje = db.scalars(select(Triaje).where(Triaje.cita_id == cita.id)).one()
    return CitaOut.desde_cita(cita, triaje)

@router.get(
    "",
    response_model=list[CitaOut],
    responses={404:{"description": "El consultorio no existe"}},
)
def listar_agenda(
    recurso_id: int = Query(gt=0),
    fecha: date = Query(),
    incluir_canceladas: bool = False,
    db: Session = Depends(get_db),
):

    if db.get(Recurso, recurso_id) is None:
        raise HTTPException(status_code=404, detail="El consultorio no existe")

    inicio_dia = datetime.combine(fecha, time.min, tzinfo=ZONA_CLINICA)
    fin_dia = inicio_dia + timedelta(days=1)

    consulta = (
        select(Cita, Triaje)
        .join(Triaje, Triaje.cita_id == Cita.id)
        .where(Cita.recurso_id == recurso_id)
        .where(Cita.periodo.overlaps(Range(inicio_dia, fin_dia)))
        .order_by(func.lower(Cita.periodo), Cita.id)
    )
    if not incluir_canceladas:
        consulta = consulta.where(Cita.estado != "cancelada")

    filas = db.execute(consulta).all()
    return [CitaOut.desde_cita(cita, triaje) for cita, triaje in filas]
