from contextlib import closing
from datetime import date
from typing import Literal
import re
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from database import get_db
from security import get_current_user_id
router = APIRouter()
Meal = Literal['BREAKFAST','LUNCH','AFTERNOON','SNACK']
class Slot(BaseModel):
    schedule_date: date
    meal_type: Meal
class Times(Slot):
    start_time: str
    end_time: str
class Add(Slot):
    recipe_id: int

def session(c, user, body):
    args=(user,body.schedule_date.isoformat(),body.meal_type)
    c.execute('INSERT OR IGNORE INTO catalog_cooking_sessions(user_id,schedule_date,meal_type) VALUES(?,?,?)',args)
    return c.execute('SELECT id FROM catalog_cooking_sessions WHERE user_id=? AND schedule_date=? AND meal_type=?',args).fetchone()[0]

@router.get('/schedule')
def schedule(date_from: date, date_to: date, user_id: int = Depends(get_current_user_id)):
    if not 0 <= (date_to-date_from).days <= 31: raise HTTPException(422,'Khoảng ngày không hợp lệ')
    with closing(get_db()) as c:
        result=[]
        for row in c.execute('SELECT * FROM catalog_cooking_sessions WHERE user_id=? AND schedule_date BETWEEN ? AND ? ORDER BY schedule_date,meal_type',(user_id,date_from.isoformat(),date_to.isoformat())):
            item=dict(row)
            item['items']=[dict(r) for r in c.execute('SELECT i.id,i.recipe_id,r.title,r.cover_image_url,r.is_active AS available FROM catalog_cooking_session_items i JOIN catalog_recipes r ON r.id=i.recipe_id WHERE i.session_id=? ORDER BY i.id',(row['id'],))]
            result.append(item)
        return result

@router.put('/schedule/session')
def times(body: Times,user_id: int = Depends(get_current_user_id)):
    if not all(re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',t) for t in (body.start_time,body.end_time)) or body.start_time>=body.end_time:
        raise HTTPException(422,'Khung giờ không hợp lệ')
    with closing(get_db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        sid=session(c,user_id,body)
        c.execute('UPDATE catalog_cooking_sessions SET start_time=?,end_time=? WHERE id=?',(body.start_time,body.end_time,sid))
    return {'status':'success'}

@router.post('/schedule/items')
def add(body: Add,user_id: int = Depends(get_current_user_id)):
    with closing(get_db()) as c, c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM catalog_recipe_saved s JOIN catalog_recipes r ON r.id=s.recipe_id WHERE s.user_id=? AND s.recipe_id=? AND r.is_active=1',(user_id,body.recipe_id)).fetchone():
            raise HTTPException(404,'Công thức chưa lưu hoặc không khả dụng')
        sid=session(c,user_id,body)
        c.execute('INSERT OR IGNORE INTO catalog_cooking_session_items(session_id,recipe_id) VALUES(?,?)',(sid,body.recipe_id))
    return {'status':'success'}

@router.delete('/schedule/items/{item_id}')
def remove(item_id:int,user_id:int=Depends(get_current_user_id)):
    with closing(get_db()) as c, c:
        if not c.execute('DELETE FROM catalog_cooking_session_items WHERE id=? AND session_id IN (SELECT id FROM catalog_cooking_sessions WHERE user_id=?)',(item_id,user_id)).rowcount:
            raise HTTPException(404,'Không tìm thấy món trong lịch')
        c.execute('DELETE FROM catalog_cooking_sessions WHERE user_id=? AND start_time IS NULL AND NOT EXISTS (SELECT 1 FROM catalog_cooking_session_items i WHERE i.session_id=catalog_cooking_sessions.id)',(user_id,))
    return {'status':'success'}
