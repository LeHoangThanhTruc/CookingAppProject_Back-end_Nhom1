import os
import shutil
from pathlib import Path
from uuid import uuid4
from contextlib import closing
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from pydantic import BaseModel
from PIL import Image
from database import get_db
from security import get_current_user_id

router = APIRouter()
Kind = Literal['reviews']
FORMATS = {'image/jpeg':('.jpg','JPEG'), 'image/png':('.png','PNG'), 'image/webp':('.webp','WEBP'), 'video/mp4':('.mp4',None)}

class Reaction(BaseModel):
    reaction_type: Literal['LIKE','DISLIKE','NONE']

def require_recipe(conn, recipe_id):
    if not conn.execute('SELECT 1 FROM catalog_recipes WHERE id=? AND is_active=1',(recipe_id,)).fetchone():
        raise HTTPException(404,'Không tìm thấy công thức')

def tables(kind):
    return ('catalog_recipe_'+kind, 'catalog_recipe_'+kind[:-1]+'_media', 'catalog_recipe_'+kind[:-1]+'_reactions', kind[:-1]+'_id')

def item(conn, kind, recipe_id, item_id, user_id, owner=False):
    table, _, _, _ = tables(kind)
    row = conn.execute(f'SELECT * FROM {table} WHERE id=? AND recipe_id=?',(item_id,recipe_id)).fetchone()
    if row is None: raise HTTPException(404,'Không tìm thấy nội dung')
    if owner and row['user_id'] != user_id: raise HTTPException(403,'Không có quyền chỉnh sửa nội dung')
    return row

def serialize(conn, kind, row, user_id):
    _, media, reactions, fk = tables(kind)
    result = dict(row)
    result['is_owner'] = row['user_id']==user_id
    result['author'] = dict(conn.execute('SELECT id AS user_id, username, full_name, avatar_url FROM users WHERE id=?',(row['user_id'],)).fetchone())
    result['media_list'] = [dict(x) for x in conn.execute(f'SELECT id,media_url,media_type,sort_order FROM {media} WHERE {fk}=? ORDER BY sort_order,id',(row['id'],))]
    counts = dict(conn.execute(f'SELECT reaction_type,COUNT(*) FROM {reactions} WHERE {fk}=? GROUP BY reaction_type',(row['id'],)).fetchall())
    result['like_count']=counts.get('LIKE',0); result['dislike_count']=counts.get('DISLIKE',0)
    mine=conn.execute(f'SELECT reaction_type FROM {reactions} WHERE {fk}=? AND user_id=?',(row['id'],user_id)).fetchone()
    result['my_reaction']=mine[0] if mine else 'NONE'
    return result

@router.get('/recipes/{recipe_id}/interactions/{kind}')
def listing(recipe_id:int, kind:Kind, limit:int=Query(30,ge=1,le=100), offset:int=Query(0,ge=0), rating:int|None=Query(None,ge=1,le=5), mine:bool=False, user_id:int=Depends(get_current_user_id)):
    with closing(get_db()) as conn:
        require_recipe(conn,recipe_id)
        table,_,_,_=tables(kind)
        where='recipe_id=?'; args=[recipe_id]
        if rating is not None: where+=' AND rating=?'; args.append(rating)
        if mine: where+=' AND user_id=?'; args.append(user_id)
        rows=conn.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?',(*args,limit,offset)).fetchall()
        total=conn.execute(f'SELECT COUNT(*) FROM {table} WHERE {where}',args).fetchone()[0]
        return {'data':[serialize(conn,kind,r,user_id) for r in rows],'total':total}

def root(): return Path(os.getenv('UPLOAD_DIR','uploads')).expanduser().resolve()

def stage(files, directory):
    if len(files)>10: raise HTTPException(400,'Tối đa 10 tệp')
    result=[]
    for f in files:
        fmt=FORMATS.get((f.content_type or '').lower())
        if not fmt: raise HTTPException(415,'Chỉ hỗ trợ JPEG, PNG, WebP, MP4')
        ext, image_format=fmt
        path=directory/(uuid4().hex+ext)
        size=0
        with path.open('xb') as out:
            while chunk:=f.file.read(1024*1024):
                size+=len(chunk)
                if size>(8 if image_format else 50)*1024*1024: raise HTTPException(413,'Tệp quá lớn')
                out.write(chunk)
        try:
            if image_format:
                with Image.open(path) as im:
                    if im.format!=image_format: raise ValueError()
                    im.verify()
            else:
                with path.open('rb') as inp: header=inp.read(12)
                if len(header)<12 or header[4:8]!=b'ftyp': raise ValueError()
        except Exception: raise HTTPException(400,'Tệp media không hợp lệ')
        result.append((path,'IMAGE' if image_format else 'VIDEO'))
    return result

def cleanup_urls(urls):
    base=root()
    for url in urls:
        if not url.startswith('/uploads/catalog_recipes/'): continue
        path=(base/url.removeprefix('/uploads/')).resolve()
        if path.is_relative_to(base/'catalog_recipes'):
            try: path.unlink(missing_ok=True)
            except OSError: pass

def write(recipe_id,kind,user_id,content,rating,parent_id,files,item_id=None,replace_media=False):
    content=content.strip()
    if len(content)>500: raise HTTPException(400,'Tối đa 500 ký tự')
    if kind=='reviews' and (rating is None or not 1<=rating<=5): raise HTTPException(400,'Chọn 1–5 sao')
    base=root(); pending=base.parent/(base.name+'_pending')/'catalog'/str(user_id)/uuid4().hex
    pending.mkdir(parents=True)
    created=[]; old=[]; committed=False
    table,media,_,fk=tables(kind)
    try:
        staged=stage(files,pending)
        with closing(get_db()) as conn:
            conn.execute('BEGIN IMMEDIATE'); require_recipe(conn,recipe_id)
            if item_id is not None:
                item(conn,kind,recipe_id,item_id,user_id,True)
            elif kind=='reviews':
                if conn.execute(f'SELECT 1 FROM {table} WHERE recipe_id=? AND user_id=?',(recipe_id,user_id)).fetchone(): raise HTTPException(409,'Bạn đã đánh giá công thức này')
            elif parent_id is not None:
                item(conn,kind,recipe_id,parent_id,user_id)
            if item_id is None:
                field='rating' if kind=='reviews' else 'parent_id'
                item_id=conn.execute(f'INSERT INTO {table}(recipe_id,user_id,content,{field}) VALUES(?,?,?,?)',(recipe_id,user_id,content,rating if kind=='reviews' else parent_id)).lastrowid
            else:
                conn.execute(f'UPDATE {table} SET content=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',(content,item_id))
                if kind=='reviews': conn.execute(f'UPDATE {table} SET rating=? WHERE id=?',(rating,item_id))
            if replace_media:
                old=[r[0] for r in conn.execute(f'SELECT media_url FROM {media} WHERE {fk}=?',(item_id,))]
                conn.execute(f'DELETE FROM {media} WHERE {fk}=?',(item_id,))
            existing=conn.execute(f'SELECT COUNT(*) FROM {media} WHERE {fk}=?',(item_id,)).fetchone()[0]
            if existing+len(staged)>10: raise HTTPException(400,'Tối đa 10 tệp')
            if kind=='comments' and not content and not existing and not staged: raise HTTPException(400,'Bình luận không được trống')
            for i,(source,typ) in enumerate(staged,existing):
                dest=base/'catalog_recipes'/str(recipe_id)/kind/str(item_id)/source.name
                dest.parent.mkdir(parents=True,exist_ok=True); created.append(dest); shutil.copyfile(source,dest)
                conn.execute(f'INSERT INTO {media}({fk},media_url,media_type,sort_order) VALUES(?,?,?,?)',(item_id,'/uploads/'+dest.relative_to(base).as_posix(),typ,i))
            result=serialize(conn,kind,item(conn,kind,recipe_id,item_id,user_id),user_id)
            conn.commit(); committed=True
        cleanup_urls(old)
        return result
    finally:
        if not committed:
            for path in created: path.unlink(missing_ok=True)
        shutil.rmtree(pending,ignore_errors=True)
        for f in files: f.file.close()

@router.post('/recipes/{recipe_id}/interactions/{kind}',status_code=201)
def create(recipe_id:int,kind:Kind,content:str=Form(''),rating:int|None=Form(None),parent_id:int|None=Form(None),files:list[UploadFile]=File(default=[]),user_id:int=Depends(get_current_user_id)):
    return write(recipe_id,kind,user_id,content,rating,parent_id,files)

@router.put('/recipes/{recipe_id}/interactions/{kind}/{item_id}')
def edit(recipe_id:int,kind:Kind,item_id:int,content:str=Form(''),rating:int|None=Form(None),replace_media:bool=Form(False),files:list[UploadFile]=File(default=[]),user_id:int=Depends(get_current_user_id)):
    return write(recipe_id,kind,user_id,content,rating,None,files,item_id,replace_media)

@router.delete('/recipes/{recipe_id}/interactions/{kind}/{item_id}')
def delete(recipe_id:int,kind:Kind,item_id:int,user_id:int=Depends(get_current_user_id)):
    table,media,_,fk=tables(kind)
    with closing(get_db()) as conn:
        conn.execute('BEGIN IMMEDIATE'); require_recipe(conn,recipe_id); item(conn,kind,recipe_id,item_id,user_id,True)
        if kind=='comments':
            urls=[r[0] for r in conn.execute(f'WITH RECURSIVE descendants(id) AS (SELECT ? UNION SELECT c.id FROM {table} c JOIN descendants d ON c.parent_id=d.id WHERE c.recipe_id=?) SELECT media_url FROM {media} WHERE {fk} IN (SELECT id FROM descendants)',(item_id,recipe_id))]
        else: urls=[r[0] for r in conn.execute(f'SELECT media_url FROM {media} WHERE {fk}=?',(item_id,))]
        conn.execute(f'DELETE FROM {table} WHERE id=?',(item_id,)); conn.commit()
    cleanup_urls(urls)
    return {'status':'success'}

@router.post('/recipes/{recipe_id}/interactions/{kind}/{item_id}/react')
def react(recipe_id:int,kind:Kind,item_id:int,request:Reaction,user_id:int=Depends(get_current_user_id)):
    _,_,reactions,fk=tables(kind)
    with closing(get_db()) as conn:
        conn.execute('BEGIN IMMEDIATE'); require_recipe(conn,recipe_id); row=item(conn,kind,recipe_id,item_id,user_id)
        if request.reaction_type=='NONE': conn.execute(f'DELETE FROM {reactions} WHERE {fk}=? AND user_id=?',(item_id,user_id))
        else: conn.execute(f'INSERT INTO {reactions}({fk},user_id,reaction_type) VALUES(?,?,?) ON CONFLICT({fk},user_id) DO UPDATE SET reaction_type=excluded.reaction_type',(item_id,user_id,request.reaction_type))
        result=serialize(conn,kind,row,user_id); conn.commit(); return result
