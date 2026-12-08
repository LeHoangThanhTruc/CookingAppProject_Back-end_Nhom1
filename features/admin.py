"""Server-rendered administration pages for managing posts."""

from html import escape
from typing import Optional
from datetime import datetime

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from database import get_db
from features.auth import RegisterRequest, _find_user_for_login, register, verify_password
from features.user_profile import UpdateMyProfileRequest, update_my_profile


router = APIRouter()


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


def _page(title: str, content: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='vi'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{escape(title)}</title><style>"
        "body{font-family:Arial,sans-serif;max-width:1100px;margin:32px auto;padding:0 16px;color:#1f2937}"
        "header{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #d1d5db;padding-bottom:16px}"
        "a,button{color:#075985}button{font:inherit;padding:8px 12px;cursor:pointer}"
        "input,select,textarea{box-sizing:border-box;width:100%;padding:8px;margin:5px 0 14px;font:inherit}"
        "textarea{min-height:120px}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}"
        "table{border-collapse:collapse;width:100%;margin-top:20px}th,td{padding:10px;border-bottom:1px solid #d1d5db;text-align:left;vertical-align:top}"
        ".actions{display:flex;gap:10px;align-items:center}.danger{color:#b91c1c}.error{color:#b91c1c}.muted{color:#6b7280}"
        ".dashboard{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:24px}.chart{border:1px solid #d1d5db;padding:16px}"
        ".pie{width:190px;height:190px;border-radius:50%;margin:16px auto}.legend{list-style:none;padding:0}.legend li{margin:8px 0}"
        "</style></head><body>"
        f"{content}</body></html>"
    )


def _admin_id(request: Request) -> Optional[int]:
    user_id = request.session.get("admin_user_id")
    if not isinstance(user_id, int):
        return None
    connection = get_db()
    try:
        row = connection.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
        return user_id if row is not None and row["role"] == "ADMIN" else None
    finally:
        connection.close()


def _require_admin(request: Request) -> Optional[RedirectResponse]:
    if _admin_id(request) is not None:
        return None
    request.session.clear()
    return _redirect("/admin/login")


def _post_not_found() -> None:
    raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _admin_id(request) is not None:
        return _redirect("/admin/posts")
    return _page(
        "Đăng nhập quản trị",
        "<main><h1>Quản trị Cooking App</h1>"
        "<form method='post'><label>Tên tài khoản hoặc email"
        "<input name='identifier' required autofocus></label><label>Mật khẩu"
        "<input type='password' name='password' required></label>"
        "<button type='submit'>Đăng nhập</button></form></main>",
    )


@router.post("/login", response_class=HTMLResponse)
def login(request: Request, identifier: str = Form(...), password: str = Form(...)):
    connection = get_db()
    try:
        user = _find_user_for_login(connection, identifier)
        valid = user is not None and user["role"] == "ADMIN" and verify_password(password, user["password_hash"] or "")
    finally:
        connection.close()
    if not valid:
        return _page(
            "Đăng nhập quản trị",
            "<main><h1>Quản trị Cooking App</h1><p class='error'>Tài khoản không có quyền quản trị hoặc mật khẩu không đúng.</p>"
            "<p><a href='/admin/login'>Quay lại đăng nhập</a></p></main>",
        )
    request.session["admin_user_id"] = user["id"]
    return _redirect("/admin/posts")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return _redirect("/admin/login")


def _month_labels(connection):
    latest = connection.execute(
        "SELECT substr(MAX(created_at), 1, 7) AS month FROM posts"
    ).fetchone()["month"]
    anchor = datetime.strptime(latest, "%Y-%m") if latest else datetime.now()
    year, month = anchor.year, anchor.month
    labels = []
    for _ in range(6):
        labels.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(labels))


def _monthly_bar_chart(months, counts):
    width, height, baseline = 680, 260, 210
    maximum = max(max(counts), 1)
    bar_width = 65
    gap = (width - 70 - bar_width * len(months)) / max(len(months) - 1, 1)
    bars = []
    for index, (month, count) in enumerate(zip(months, counts)):
        bar_height = round(count / maximum * 150)
        x = 45 + index * (bar_width + gap)
        y = baseline - bar_height
        bars.append(
            f"<rect x='{x:.1f}' y='{y}' width='{bar_width}' height='{bar_height}' fill='#0f766e'><title>{escape(month)}: {count}</title></rect>"
            f"<text x='{x + bar_width / 2:.1f}' y='{baseline + 20}' text-anchor='middle' font-size='12'>{escape(month[5:])}/{month[:4]}</text>"
            f"<text x='{x + bar_width / 2:.1f}' y='{max(y - 6, 18)}' text-anchor='middle' font-size='12'>{count}</text>"
        )
    return (
        f"<svg viewBox='0 0 {width} {height}' role='img' aria-label='Số bài đăng theo tháng'>"
        f"<line x1='35' x2='{width - 15}' y1='{baseline}' y2='{baseline}' stroke='#6b7280'/>"
        + "".join(bars) + "</svg>"
    )


@router.get("", response_class=HTMLResponse)
@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, kind: str = "monthly"):
    denied = _require_admin(request)
    if denied:
        return denied
    if kind not in {"monthly", "type"}:
        kind = "monthly"
    connection = get_db()
    try:
        if kind == "monthly":
            months = _month_labels(connection)
            monthly_rows = connection.execute(
                "SELECT substr(created_at, 1, 7) AS month, COUNT(*) AS count FROM posts GROUP BY month"
            ).fetchall()
            monthly_counts = {row["month"]: row["count"] for row in monthly_rows}
            chart_content = (
                "<section class='chart'><h2>Số bài đăng theo tháng</h2>"
                "<p class='muted'>Sáu tháng gần nhất có dữ liệu.</p>"
                f"{_monthly_bar_chart(months, [monthly_counts.get(month, 0) for month in months])}</section>"
            )
        else:
            type_rows = connection.execute(
                "SELECT post_type, COUNT(*) AS count FROM posts GROUP BY post_type ORDER BY post_type"
            ).fetchall()
    finally:
        connection.close()

    if kind == "type":
        colors = ["#0f766e", "#2563eb", "#d97706", "#9333ea"]
        total = sum(row["count"] for row in type_rows)
        position = 0
        slices = []
        legend = []
        for index, row in enumerate(type_rows):
            percentage = (row["count"] / total * 100) if total else 0
            end = position + percentage
            color = colors[index % len(colors)]
            slices.append(f"{color} {position:.1f}% {end:.1f}%")
            legend.append(
                f"<li><span style='color:{color}'>■</span> {escape(row['post_type'])}: {row['count']} ({percentage:.1f}%)</li>"
            )
            position = end
        pie_style = "background:conic-gradient(" + ", ".join(slices or ["#e5e7eb 0 100%"]) + ")"
        chart_content = (
            "<section class='chart'><h2>Cơ cấu bài đăng theo loại</h2>"
            f"<div class='pie' role='img' aria-label='Cơ cấu bài đăng theo loại' style='{pie_style}'></div>"
            f"<ul class='legend'>{''.join(legend) or '<li class=\'muted\'>Chưa có bài viết.</li>'}</ul></section>"
        )
    monthly_selected = " selected" if kind == "monthly" else ""
    type_selected = " selected" if kind == "type" else ""
    return _page(
        "Thống kê quản trị",
        "<header><h1>Thống kê bài đăng</h1><p><a href='/admin/posts'>Bài đăng</a> · <a href='/admin/users'>Người dùng</a></p></header>"
        "<form method='get' class='actions'><label for='kind'>Loại thống kê</label><select id='kind' name='kind'>"
        f"<option value='monthly'{monthly_selected}>Bài đăng theo tháng</option>"
        f"<option value='type'{type_selected}>Loại bài viết</option></select>"
        "<button type='submit'>Làm mới thống kê</button></form>"
        f"<main class='dashboard'>{chart_content}</main>",
    )


@router.get("/posts", response_class=HTMLResponse)
def list_posts(request: Request, q: str = ""):
    denied = _require_admin(request)
    if denied:
        return denied
    query = q.strip()
    connection = get_db()
    try:
        posts = connection.execute(
            "SELECT p.id, p.caption, p.post_type, p.privacy, p.created_at, u.username "
            "FROM posts p JOIN users u ON u.id = p.user_id "
            "WHERE p.caption LIKE ? OR u.username LIKE ? "
            "ORDER BY p.created_at DESC, p.id DESC",
            (f"%{query}%", f"%{query}%"),
        ).fetchall()
        users = connection.execute("SELECT id, username FROM users ORDER BY username").fetchall()
    finally:
        connection.close()
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>"
        "<a href='/admin/posts/{}'>Xem / sửa</a></td></tr>".format(
            post["id"], escape((post["caption"] or "")[:100]), escape(post["post_type"]),
            escape(post["username"]), escape(post["created_at"]), post["id"]
        )
        for post in posts
    ) or "<tr><td colspan='6' class='muted'>Chưa có bài viết phù hợp.</td></tr>"
    owners = "".join(f"<option value='{user['id']}'>{escape(user['username'])}</option>" for user in users)
    return _page(
        "Quản lý bài đăng",
        "<header><h1>Quản lý bài đăng</h1><p><a href='/admin'>Thống kê</a> · <a href='/admin/users'>Người dùng</a></p><form method='post' action='/admin/logout'><button>Đăng xuất</button></form></header>"
        "<section><h2>Tạo bài viết thường</h2><form method='post' class='grid'><label>Người đăng<select name='user_id' required>"
        f"{owners}</select></label><label>Quyền riêng tư<select name='privacy'><option>PUBLIC</option><option>FRIENDS</option><option>ONLY_ME</option></select></label>"
        "<label style='grid-column:1/-1'>Nội dung<textarea name='caption' required maxlength='2000'></textarea></label>"
        "<button type='submit'>Tạo bài viết</button></form></section>"
        "<section><h2>Danh sách bài đăng</h2><form method='get'><label>Tìm theo nội dung hoặc người đăng"
        f"<input name='q' value='{escape(query)}'></label><button type='submit'>Tìm</button></form>"
        "<table><thead><tr><th>ID</th><th>Nội dung</th><th>Loại</th><th>Người đăng</th><th>Thời gian</th><th></th></tr></thead>"
        f"<tbody>{rows}</tbody></table></section>",
    )


@router.post("/posts")
def create_post(request: Request, user_id: int = Form(...), caption: str = Form(...), privacy: str = Form("PUBLIC")):
    denied = _require_admin(request)
    if denied:
        return denied
    caption = caption.strip()
    if not caption or privacy not in {"PUBLIC", "FRIENDS", "ONLY_ME"}:
        raise HTTPException(status_code=422, detail="Dữ liệu bài viết không hợp lệ")
    connection = get_db()
    try:
        owner = connection.execute("SELECT 1 FROM users WHERE id = ?", (user_id,)).fetchone()
        if owner is None:
            raise HTTPException(status_code=422, detail="Người đăng không tồn tại")
        cursor = connection.execute(
            "INSERT INTO posts (user_id, post_type, caption, privacy) VALUES (?, 'REGULAR', ?, ?)",
            (user_id, caption, privacy),
        )
        connection.commit()
        post_id = cursor.lastrowid
    finally:
        connection.close()
    return _redirect(f"/admin/posts/{post_id}")


@router.get("/posts/{post_id}", response_class=HTMLResponse)
def post_detail(request: Request, post_id: int):
    denied = _require_admin(request)
    if denied:
        return denied
    connection = get_db()
    try:
        post = connection.execute(
            "SELECT p.id, p.caption, p.post_type, p.privacy, p.created_at, u.username "
            "FROM posts p JOIN users u ON u.id = p.user_id WHERE p.id = ?", (post_id,)
        ).fetchone()
    finally:
        connection.close()
    if post is None:
        _post_not_found()
    return _page(
        f"Bài viết #{post_id}",
        "<header><h1>Bài viết #{}</h1><a href='/admin/posts'>← Danh sách</a></header>"
        "<p><strong>Người đăng:</strong> {} · <strong>Loại:</strong> {} · <strong>Tạo lúc:</strong> {}</p>"
        "<form method='post' action='/admin/posts/{}'><label>Nội dung<textarea name='caption' required maxlength='2000'>{}</textarea></label>"
        "<label>Quyền riêng tư<select name='privacy'>{}</select></label><button type='submit'>Lưu thay đổi</button></form>"
        "<form method='post' action='/admin/posts/{}/delete' onsubmit=\"return confirm('Xóa bài viết này?')\">"
        "<button class='danger' type='submit'>Xóa bài viết</button></form>".format(
            post_id, escape(post["username"]), escape(post["post_type"]), escape(post["created_at"]), post_id,
            escape(post["caption"] or ""), "".join(
                f"<option {'selected' if post['privacy'] == value else ''}>{value}</option>"
                for value in ("PUBLIC", "FRIENDS", "ONLY_ME")
            ), post_id
        ),
    )


@router.post("/posts/{post_id}")
def update_post(request: Request, post_id: int, caption: str = Form(...), privacy: str = Form(...)):
    denied = _require_admin(request)
    if denied:
        return denied
    caption = caption.strip()
    if not caption or privacy not in {"PUBLIC", "FRIENDS", "ONLY_ME"}:
        raise HTTPException(status_code=422, detail="Dữ liệu bài viết không hợp lệ")
    connection = get_db()
    try:
        cursor = connection.execute("UPDATE posts SET caption = ?, privacy = ? WHERE id = ?", (caption, privacy, post_id))
        connection.commit()
    finally:
        connection.close()
    if cursor.rowcount == 0:
        _post_not_found()
    return _redirect(f"/admin/posts/{post_id}")


@router.post("/posts/{post_id}/delete")
def delete_post(request: Request, post_id: int):
    denied = _require_admin(request)
    if denied:
        return denied
    connection = get_db()
    try:
        cursor = connection.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        connection.commit()
    finally:
        connection.close()
    if cursor.rowcount == 0:
        _post_not_found()
    return _redirect("/admin/posts")


def _user_not_found() -> None:
    raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")


@router.get("/users", response_class=HTMLResponse)
def list_users(request: Request, q: str = ""):
    denied = _require_admin(request)
    if denied:
        return denied
    query = q.strip()
    connection = get_db()
    try:
        users = connection.execute(
            "SELECT id, username, email, full_name, role, created_at FROM users "
            "WHERE username LIKE ? OR email LIKE ? OR full_name LIKE ? ORDER BY id DESC",
            (f"%{query}%", f"%{query}%", f"%{query}%"),
        ).fetchall()
    finally:
        connection.close()
    rows = "".join(
        "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td><a href='/admin/users/{}'>Xem / sửa</a></td></tr>".format(
            user["id"], escape(user["username"]), escape(user["email"]), escape(user["full_name"] or ""),
            escape(user["role"]), user["id"]
        )
        for user in users
    ) or "<tr><td colspan='6' class='muted'>Chưa có người dùng phù hợp.</td></tr>"
    return _page(
        "Quản lý người dùng",
        "<header><h1>Quản lý người dùng</h1><p><a href='/admin'>Thống kê</a> · <a href='/admin/posts'>Bài đăng</a></p></header>"
        "<section><h2>Tạo người dùng</h2><form method='post' class='grid'>"
        "<label>Tên tài khoản<input name='username' required minlength='3' maxlength='50'></label>"
        "<label>Email<input type='email' name='email' required></label>"
        "<label>Họ tên<input name='full_name' required minlength='3' maxlength='30'></label>"
        "<label>Mật khẩu<input type='password' name='password' required minlength='8'></label>"
        "<label>Vai trò<select name='role'><option>USER</option><option>ADMIN</option></select></label>"
        "<button type='submit'>Tạo người dùng</button></form></section>"
        "<section><h2>Danh sách người dùng</h2><form method='get'><label>Tìm theo tên, email hoặc họ tên"
        f"<input name='q' value='{escape(query)}'></label><button type='submit'>Tìm</button></form>"
        "<table><thead><tr><th>ID</th><th>Tài khoản</th><th>Email</th><th>Họ tên</th><th>Vai trò</th><th></th></tr></thead>"
        f"<tbody>{rows}</tbody></table></section>",
    )


@router.post("/users")
def create_user(
    request: Request,
    username: str = Form(...),
    email: str = Form(...),
    full_name: str = Form(...),
    password: str = Form(...),
    role: str = Form("USER"),
):
    denied = _require_admin(request)
    if denied:
        return denied
    if role not in {"USER", "ADMIN"}:
        raise HTTPException(status_code=422, detail="Vai trò không hợp lệ")
    result = register(RegisterRequest(username=username, email=email, full_name=full_name, password=password))
    user_id = result["user"]["id"]
    if role == "ADMIN":
        connection = get_db()
        try:
            connection.execute("UPDATE users SET role = 'ADMIN' WHERE id = ?", (user_id,))
            connection.commit()
        finally:
            connection.close()
    return _redirect(f"/admin/users/{user_id}")


@router.get("/users/{user_id}", response_class=HTMLResponse)
def user_detail(request: Request, user_id: int):
    denied = _require_admin(request)
    if denied:
        return denied
    connection = get_db()
    try:
        user = connection.execute(
            "SELECT id, username, email, full_name, phone_number, bio, role FROM users WHERE id = ?", (user_id,)
        ).fetchone()
    finally:
        connection.close()
    if user is None:
        _user_not_found()
    roles = "".join(
        f"<option {'selected' if user['role'] == value else ''}>{value}</option>" for value in ("USER", "ADMIN")
    )
    delete_control = "<p class='muted'>Không thể xóa chính tài khoản đang quản trị.</p>" if _admin_id(request) == user_id else (
        f"<form method='post' action='/admin/users/{user_id}/delete' onsubmit=\"return confirm('Xóa người dùng và dữ liệu liên quan?')\">"
        "<button class='danger' type='submit'>Xóa người dùng</button></form>"
    )
    return _page(
        f"Người dùng #{user_id}",
        "<header><h1>Người dùng #{}</h1><a href='/admin/users'>← Danh sách</a></header>"
        "<p><strong>Tài khoản:</strong> {} · <strong>Email:</strong> {}</p>"
        "<form method='post' action='/admin/users/{}'><div class='grid'><label>Họ tên<input name='full_name' required maxlength='30' value='{}'></label>"
        "<label>Số điện thoại<input name='phone_number' value='{}'></label><label>Vai trò<select name='role'>{}</select></label></div>"
        "<label>Giới thiệu<textarea name='bio' maxlength='500'>{}</textarea></label><button type='submit'>Lưu thay đổi</button></form>{}".format(
            user_id, escape(user["username"]), escape(user["email"]), user_id, escape(user["full_name"] or ""),
            escape(user["phone_number"] or ""), roles, escape(user["bio"] or ""), delete_control
        ),
    )


@router.post("/users/{user_id}")
def update_user(
    request: Request,
    user_id: int,
    full_name: str = Form(...),
    phone_number: str = Form(""),
    bio: str = Form(""),
    role: str = Form("USER"),
):
    denied = _require_admin(request)
    if denied:
        return denied
    if role not in {"USER", "ADMIN"}:
        raise HTTPException(status_code=422, detail="Vai trò không hợp lệ")
    update_my_profile(
        UpdateMyProfileRequest(full_name=full_name, phone_number=phone_number, bio=bio), user_id
    )
    connection = get_db()
    try:
        if _admin_id(request) == user_id and role != "ADMIN":
            raise HTTPException(status_code=422, detail="Không thể tự gỡ quyền quản trị")
        cursor = connection.execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        connection.commit()
    finally:
        connection.close()
    if cursor.rowcount == 0:
        _user_not_found()
    return _redirect(f"/admin/users/{user_id}")


@router.post("/users/{user_id}/delete")
def delete_user(request: Request, user_id: int):
    admin_id = _admin_id(request)
    if admin_id is None:
        request.session.clear()
        return _redirect("/admin/login")
    if admin_id == user_id:
        raise HTTPException(status_code=422, detail="Không thể xóa chính tài khoản đang quản trị")
    connection = get_db()
    try:
        cursor = connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
        connection.commit()
    finally:
        connection.close()
    if cursor.rowcount == 0:
        _user_not_found()
    return _redirect("/admin/users")
