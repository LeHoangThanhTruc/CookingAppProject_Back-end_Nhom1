from features.auth import hash_password
from database import get_db


def make_admin():
    connection = get_db()
    try:
        connection.execute(
            "UPDATE users SET password_hash = ?, role = 'ADMIN' WHERE id = 1",
            (hash_password("AdminPassword123"),),
        )
        connection.commit()
    finally:
        connection.close()


def login_as_admin(client):
    make_admin()
    response = client.post(
        "/admin/login",
        data={"identifier": "panda@example.com", "password": "AdminPassword123"},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_admin_posts_crud_flow(client):
    login_as_admin(client)

    created = client.post(
        "/admin/posts",
        data={"user_id": "1", "caption": "Bài viết quản trị", "privacy": "PUBLIC"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    post_id = int(created.headers["location"].rsplit("/", 1)[-1])

    details = client.get(f"/admin/posts/{post_id}")
    assert details.status_code == 200
    assert "Bài viết quản trị" in details.text

    updated = client.post(
        f"/admin/posts/{post_id}",
        data={"caption": "Nội dung đã cập nhật", "privacy": "ONLY_ME"},
        follow_redirects=False,
    )
    assert updated.status_code == 303
    assert "Nội dung đã cập nhật" in client.get(f"/admin/posts/{post_id}").text

    deleted = client.post(f"/admin/posts/{post_id}/delete", follow_redirects=False)
    assert deleted.status_code == 303
    assert client.get(f"/admin/posts/{post_id}").status_code == 404


def test_admin_posts_rejects_standard_user(client):
    response = client.get("/admin/posts", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"


def test_admin_users_crud_flow(client):
    login_as_admin(client)

    created = client.post(
        "/admin/users",
        data={
            "username": "newchef",
            "email": "newchef@example.com",
            "full_name": "Đầu bếp mới",
            "password": "NewChefPassword123",
            "role": "USER",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303
    user_id = int(created.headers["location"].rsplit("/", 1)[-1])

    details = client.get(f"/admin/users/{user_id}")
    assert details.status_code == 200
    assert "Đầu bếp mới" in details.text

    updated = client.post(
        f"/admin/users/{user_id}",
        data={"full_name": "Đầu bếp đã cập nhật", "phone_number": "0902234567", "bio": "Yêu nấu ăn", "role": "USER"},
        follow_redirects=False,
    )
    assert updated.status_code == 303
    assert "Đầu bếp đã cập nhật" in client.get(f"/admin/users/{user_id}").text

    deleted = client.post(f"/admin/users/{user_id}/delete", follow_redirects=False)
    assert deleted.status_code == 303
    assert client.get(f"/admin/users/{user_id}").status_code == 404


def test_admin_dashboard_shows_two_post_charts(client):
    login_as_admin(client)
    connection = get_db()
    try:
        connection.execute(
            "INSERT INTO posts (user_id, post_type, caption, privacy, created_at) VALUES (1, 'REGULAR', 'Thống kê', 'PUBLIC', '2026-12-01 10:00:00')"
        )
        connection.execute(
            "INSERT INTO posts (user_id, post_type, caption, privacy, created_at) VALUES (1, 'RECIPE', 'Công thức', 'PUBLIC', '2026-11-01 10:00:00')"
        )
        connection.commit()
    finally:
        connection.close()

    response = client.get("/admin/dashboard?kind=type")

    assert response.status_code == 200
    assert "Cơ cấu bài đăng theo loại" in response.text
    assert "REGULAR" in response.text
    assert "name='kind'" in response.text
    assert "selected>Loại bài viết</option>" in response.text
    assert "Làm mới thống kê" in response.text
    assert "Số bài đăng theo tháng" not in response.text
