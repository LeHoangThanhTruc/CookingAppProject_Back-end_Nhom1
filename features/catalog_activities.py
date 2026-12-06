from contextlib import closing
from fastapi import APIRouter, Depends
from database import get_db
from security import get_current_user_id
router = APIRouter()

@router.get('/reviews/me')
def reviews(user_id: int = Depends(get_current_user_id)):
    with closing(get_db()) as c:
        return [dict(r) for r in c.execute("""SELECT v.id, v.recipe_id, v.rating, v.content,
            v.created_at, v.updated_at, r.title, r.cover_image_url
            FROM catalog_recipe_reviews v JOIN catalog_recipes r ON r.id=v.recipe_id
            WHERE v.user_id=? AND r.is_active=1 ORDER BY v.updated_at DESC,v.id DESC""", (user_id,))]
