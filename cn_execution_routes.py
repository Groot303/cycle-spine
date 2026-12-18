"""Authenticated ledger mutations for both account modes."""
from datetime import date as Date
import hmac
from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from cn_execution_plan import build_execution_plan, lab, ledger

Mode = Literal["live","paper"]


class Position(BaseModel):
    account_mode: Mode
    code: str = Field(pattern=r"^[0-9]{6}$")
    name: str = Field(min_length=1,max_length=80)
    shares: int = Field(gt=0)
    available_shares: int = Field(ge=0)
    cost_price: float = Field(gt=0, allow_inf_nan=False)
    entry_date: Date
    strategy_id: str = ""
    thesis: str = ""


class Trade(BaseModel):
    account_mode: Mode
    code: str = Field(pattern=r"^[0-9]{6}$")
    name: str
    trade_date: Date
    side: Literal["buy","sell","unfilled"]
    strategy_id: str = ""
    planned_price: float | None = Field(default=None,ge=0)
    actual_price: float | None = Field(default=None,ge=0)
    shares: int = Field(ge=0)
    fee: float = Field(default=0,ge=0)
    pnl: float = 0
    rule_followed: bool = True
    note: str = ""


def execution_router(store, token_provider):
    router=APIRouter(prefix="/api/cn")

    def require(request):
        token=token_provider()
        if not token:
            raise HTTPException(403,"未配置写入口令")
        if not hmac.compare_digest(token.encode(),request.headers.get("x-api-token","").encode()):
            raise HTTPException(401,"口令无效")

    @router.get("/execution-plan")
    def plan(mode:Mode="paper", date:Date|None=None):
        return build_execution_plan(store,mode,str(date) if date else None)

    @router.get("/strategy-lab")
    def strategy_lab():
        return lab()

    @router.get("/positions")
    def positions(mode:Mode="paper"):
        return ledger(store,mode)

    @router.get("/trades")
    def trades(mode:Mode="paper"):
        return ledger(store,mode,True)

    def insert(table,model,suffix=""):
        values=model.model_dump(mode="json")
        with store.db() as db:
            db.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({','.join('?' for _ in values)}) {suffix}",tuple(values.values()))
        return {"status":"saved"}

    @router.post("/positions")
    def save_position(request:Request, body:Position):
        require(request)
        if body.available_shares>body.shares:
            raise HTTPException(422,"可卖数量超过持仓")
        fields=("name","shares","available_shares","cost_price","entry_date","strategy_id","thesis")
        return insert("cn_positions",body,"ON CONFLICT(account_mode,code) DO UPDATE SET updated_at=CURRENT_TIMESTAMP,"+
                      ",".join(f"{k}=excluded.{k}" for k in fields))

    @router.delete("/positions/{position_id}")
    def delete_position(position_id:int, request:Request, mode:Mode="paper"):
        require(request)
        with store.db() as db:
            if not db.execute("DELETE FROM cn_positions WHERE id=? AND account_mode=?",(position_id,mode)).rowcount:
                raise HTTPException(404,"持仓不存在")
        return {"status":"deleted"}

    @router.post("/trades")
    def save_trade(request:Request,body:Trade):
        require(request)
        return insert("cn_trade_journal",body)

    return router
