from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path
from django.contrib.sitemaps.views import sitemap

from main import views
from main.sitemaps import ArticleSitemap
from django.contrib.auth import views as auth_views


urlpatterns = [
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": {"articles": ArticleSitemap}},
        name="django.contrib.sitemaps.views.sitemap"
    ),

    path(
        "admin/",
        admin.site.urls
    ),

    path(
        "",
        views.article_list
    ),

    path(
    "ranking/",
    views.article_ranking,
    name="article_ranking"
    ),

    
    path(
    "ranking/genre/",
    views.genre_ranking_index,
    name="genre_ranking_index"
    ),

    path(
    "ranking/genre/<slug:genre_slug>/",
    views.genre_ranking,
    name="genre_ranking"
    ),

    
    path(
    "ranking/category/<slug:category_slug>/",
    views.category_ranking,
    name="category_ranking"
    ),

    path(
    "ranking/recent/",
    views.recent_ranking,
    name="recent_ranking"
    ),



       # カテゴリー別ページ
    path(
        "category/<slug:category_slug>/",
        views.category_list,
        name="category_list"
    ),

        # ジャンル別ページ
    path(
        "genre/<slug:genre_slug>/",
        views.genre_list,
        name="genre_list"
    ),

    path(
        "ai/article-assistant/",
        views.ai_article_assistant,
        name="ai_article_assistant"
    ),

    path(
        "articles/new/",
        views.article_create
    ),

    path(
        "artists/search/",
        views.artist_search,
        name="artist_search"
    ),

    path(
        "artists/create/",
        views.artist_create,
        name="artist_create"
    ),

    path(
        "artists/<int:artist_id>/",
        views.artist_detail,
        name="artist_detail"
    ),

    path(
        "articles/upload-body-image/",
        views.article_body_image_upload,
        name="article_body_image_upload"
    ),

    path(
        "articles/<int:article_id>/",
        views.article_detail
    ),

    path(
        "articles/<int:article_id>/like/",
        views.article_like,
        name="article_like"
    ),

    path(
        "articles/<int:article_id>/edit/",
        views.article_edit,
        name="article_edit"
    ),

    path(
        "articles/<int:article_id>/delete/",
        views.article_delete
    ),

    path(
        "register/",
        views.register
    ),

    path(
        "verify-email/<uidb64>/<token>/",
        views.verify_email,
        name="verify_email"
    ),

    path(
        "resend-verification/",
        views.resend_verification,
        name="resend_verification"
    ),

    
    path(
        "login/",
        views.login_view,
        name="login",
    ),

    
    # パスワード再設定
    path(
        "password-reset/",
        views.password_reset_request,
        name="password_reset",
    ),

    path(
        "password-reset/done/",
        views.password_reset_done,
        name="password_reset_done",
    ),

    path(
        "password-reset/<uidb64>/<token>/",
        views.password_reset_confirm,
        name="password_reset_confirm",
    ),

    path(
        "password-reset/complete/",
        views.password_reset_complete,
        name="password_reset_complete",
    ),


    path(
    "my-articles/",
    views.my_articles,
    name="my_articles"
    ),

    
    path(
        "profile/edit/",
        views.profile_edit,
        name="profile_edit"
    ),

    
    path(
        "users/<str:username>/",
        views.public_profile,
        name="public_profile"
    ),

    path(
        "users/<str:username>/follow/",
        views.follow_user,
        name="follow_user"
    ),

    path(
    "users/<str:username>/unfollow/",
    views.unfollow_user,
    name="unfollow_user"
    ),

    path(
    "users/<str:username>/followers/",
    views.follower_list,
    name="follower_list"
    ),

    path(
    "users/<str:username>/following/",
    views.following_list,
    name="following_list"
    ),



    path(
        "logout/",
        views.logout_view
    ),


    path(
        "private-users/", 
        views.user_list, name="user_list"
    ),

    path(
        "users/<str:username>/",
        views.public_profile
    ),

    path("privacy/", views.privacy, name="privacy"),
    path("terms/", views.terms, name="terms"),
    path("about/", views.about, name="about"),
    path("contact/", views.contact, name="contact"),
    path("guide/", views.guide, name="guide"),
    path("partnership/", views.partnership, name="partnership"),
    path("operator/", views.operator, name="operator"),  # ← 追加
    path("withdrawal/", views.withdrawal, name="withdrawal"),
    path("withdrawal/confirm/", views.withdrawal_confirm_page, name="withdrawal_confirm_page"),
    path("withdrawal/submit/", views.withdrawal_confirm, name="withdrawal_confirm"),

    
]


urlpatterns += static(
    settings.MEDIA_URL,
    document_root=settings.MEDIA_ROOT
)

# 共通エラーページ
handler400 = views.custom_400
handler403 = views.custom_403
handler404 = views.custom_404
handler500 = views.custom_500


