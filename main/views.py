import os
import secrets
import nh3
import hashlib
from django.core.cache import cache
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_POST
from django.db.models import F
import logging

from django.conf import settings
from django.shortcuts import (
    render,
    redirect,
    get_object_or_404,
)
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.contrib.auth.forms import SetPasswordForm
from django.core.mail import EmailMessage, send_mail
from django.views.decorators.http import require_http_methods
from django.template.loader import get_template


from .models import (
    Article,
    Artist,
    ArticleLike,
    ArticleView,
    Profile,
    Comment,
    Follow,
    AIUsage,
    ArticleImage,
)

from django.core.paginator import Paginator

from django.contrib.auth.tokens import default_token_generator
from django.utils.http import (
    urlsafe_base64_encode,
    urlsafe_base64_decode,
)
from django.utils.encoding import force_bytes
from django.utils import timezone
from django.urls import reverse
from datetime import timedelta
from django.db.models import Count, Q
from openai import OpenAI
from io import BytesIO
from PIL import Image, ImageOps, UnidentifiedImageError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from html.parser import HTMLParser
from django.db.models import Q




logger = logging.getLogger(__name__)


# 記事本文で使用できるHTMLタグ
ARTICLE_CONTENT_TAGS = {
    "p",
    "br",
    "strong",
    "b",
    "em",
    "i",
    "u",
    "s",
    "h1",
    "h2",
    "h3",
    "ol",
    "ul",
    "li",
    "blockquote",
    "pre",
    "code",
    "a",
    "img",
    "span",
}


def process_uploaded_image(uploaded_file, max_size_mb):
    """
    画像の形式・容量を確認し、長辺1920px以内に縮小して
    WebP形式に圧縮する。
    """
    if not uploaded_file:
        return None

    max_size = max_size_mb * 1024 * 1024

    # アップロード時の元画像サイズを確認
    if uploaded_file.size > max_size:
        raise ValidationError(
            f"画像は{max_size_mb}MB以下にしてください。"
        )

    try:
        image = Image.open(uploaded_file)
        image_format = image.format

        # 対応する画像形式を確認
        if image_format not in ("JPEG", "PNG", "WEBP"):
            raise ValidationError(
                "JPEG・PNG・WebP形式の画像を選択してください。"
            )

        # 画像が正常に読み込めるか確認
        image.verify()
        uploaded_file.seek(0)

        # 画像を再度開く
        image = Image.open(uploaded_file)

        # 写真の向きを正しく調整
        image = ImageOps.exif_transpose(image)

        # 長辺を1920px以内に縮小
        if image.width > 1920 or image.height > 1920:
            image.thumbnail(
                (1920, 1920),
                Image.Resampling.LANCZOS
            )

        # 透明部分がある画像はRGBAに変換
        if "A" in image.getbands():
            image = image.convert("RGBA")
        else:
            image = image.convert("RGB")

        # WebP形式に圧縮
        output = BytesIO()

        image.save(
            output,
            format="WEBP",
            quality=82,
            method=6
        )

        uploaded_file.seek(0)

        # WebP形式の画像として返す
        return ContentFile(
            output.getvalue(),
            name="upload.webp"
        )

    except ValidationError:
        raise

    except (UnidentifiedImageError, OSError, ValueError):
        raise ValidationError(
            "画像を正しく読み込めませんでした。"
            "別の画像を選択してください。"
        )

# 記事本文のHTMLを安全に整える
def sanitize_article_content(content, allowed_image_urls=None):
    allowed_image_urls = set(allowed_image_urls or [])

    def filter_attribute(tag, attribute, value):
        if tag == "img" and attribute == "src":
            if value in allowed_image_urls:
                return value
            return None

        if tag == "img" and attribute == "alt":
            return value[:200]

        return value

    return nh3.clean(
        content,
        tags=ARTICLE_CONTENT_TAGS,
        attributes={
            "a": {"href", "title"},
            "span": {"class"},
            "img": {"src", "alt"},
        },
        attribute_filter=filter_attribute,
        strip_comments=True,
        link_rel="noopener noreferrer",
    )

# 記事本文用画像の一時アップロード
@login_required
@require_POST
def article_body_image_upload(request):

    uploaded_file = request.FILES.get("image")

    if not uploaded_file:
        return JsonResponse(
            {"error": "画像が選択されていません。"},
            status=400
        )

    # ユーザーごとの一時保存先
    temp_root = (
        settings.ARTICLE_TEMP_ROOT / str(request.user.id)
    )

    storage = FileSystemStorage(
        location=temp_root,
        base_url=(
            settings.MEDIA_URL
            + "article_temp/"
            + str(request.user.id)
            + "/"
        )
    )



    try:
        processed_image = process_uploaded_image(
            uploaded_file,
            2
        )

        filename = (
            secrets.token_hex(16)
            + "."
            + processed_image.name.rsplit(".", 1)[-1]
        )

        saved_name = storage.save(
            filename,
            processed_image
        )

        return JsonResponse({
            "url": storage.url(saved_name)
        })

    except ValidationError as e:
        return JsonResponse(
            {"error": e.messages[0]},
            status=400
        )

# 記事本文から画像URLを取り出す
class ArticleImageParser(HTMLParser):

    def __init__(self):
        super().__init__()
        self.image_urls = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "img":
            attributes = dict(attrs)
            src = attributes.get("src")

            if src:
                self.image_urls.append(src)

# ログインユーザーの一時画像を取得する
def get_user_temp_article_images(user):

    temp_root = (
        settings.ARTICLE_TEMP_ROOT / str(user.id)
    )

    storage = FileSystemStorage(
        location=temp_root,
        base_url=(
            settings.MEDIA_URL
            + "article_temp/"
            + str(user.id)
            + "/"
        )
    )

    image_urls = {}

    if os.path.isdir(temp_root):
        for filename in os.listdir(temp_root):

            file_path = temp_root / filename

            if os.path.isfile(file_path):
                image_urls[storage.url(filename)] = filename

    return storage, image_urls

# 記事本文の画像URLを取得する
def get_article_body_image_urls(content):

    parser = ArticleImageParser()
    parser.feed(content or "")

    return list(dict.fromkeys(parser.image_urls))

# 本文画像の所有者と枚数を確認する
def validate_article_body_images(content, user, article=None):

    storage, temp_images = get_user_temp_article_images(user)

    image_urls = get_article_body_image_urls(content)

    if len(image_urls) > 5:
        raise ValidationError(
            "本文画像は最大5枚までです。"
        )

    existing_urls = set()

    if article:
        for article_image in article.extra_images.all():
            if article_image.image:
                existing_urls.add(article_image.image.url)

    allowed_urls = existing_urls | set(temp_images.keys())

    for url in image_urls:
        if url not in allowed_urls:
            raise ValidationError(
                "使用できない画像が本文に含まれています。画像を選び直してください。"
            )

    return sanitize_article_content(
        content,
        allowed_image_urls=set(image_urls)
    )

# 一時画像を記事の正式な画像として保存する
def save_article_body_images(article, content, user):

    storage, temp_images = get_user_temp_article_images(user)

    image_urls = get_article_body_image_urls(content)

    existing_images = {
        image.image.url: image
        for image in article.extra_images.all()
        if image.image
    }

    url_replacements = {}

    for url in image_urls:

        # 既存画像ならそのまま維持
        if url in existing_images:
            continue

        # 本人の一時画像以外は拒否
        if url not in temp_images:
            raise ValidationError(
                "使用できない画像が含まれています。"
            )

        filename = temp_images[url]

        with storage.open(filename, "rb") as image_file:
            image_data = ContentFile(
                image_file.read(),
                name=os.path.basename(filename)
            )

        article_image = ArticleImage(article=article)
        article_image.image.save(
            os.path.basename(filename),
            image_data,
            save=False
        )
        article_image.save()

        # 新しい正式保存先のURLを記録
        url_replacements[url] = article_image.image.url

        # 正式保存できた一時画像を削除
        storage.delete(filename)

    # 本文の画像URLを正式保存先に置き換える
    for old_url, new_url in url_replacements.items():
        content = content.replace(old_url, new_url)

    # 本文から削除された既存画像を整理
    for url, article_image in existing_images.items():

        if url not in image_urls:
            if article_image.image:
                article_image.image.delete(save=False)

            article_image.delete()

    return content



@require_POST
def article_like(request, article_id):
    article = get_object_or_404(
        Article,
        id=article_id
    )

    # Cookieに保存する、この記事専用の識別キー
    cookie_name = f"liked_article_{article.id}"

    # すでにいいね済みなら、件数を増やさない
    if request.COOKIES.get(cookie_name) == "1":
        return JsonResponse({
            "success": True,
            "liked": True,
            "like_count": article.like_count,
        })

    
    # いいねの日時を記録する
    ArticleLike.objects.create(
        article=article
    )

    # 累計いいね数を安全に1増やす
    Article.objects.filter(
        id=article.id
    ).update(
        like_count=F("like_count") + 1
    )


    article.refresh_from_db()

    response = JsonResponse({
        "success": True,
        "liked": True,
        "like_count": article.like_count,
    })

    # Cookieを約1年間保存
    response.set_cookie(
        cookie_name,
        "1",
        max_age=60 * 60 * 24 * 365,
        secure=not settings.DEBUG,
        httponly=True,
        samesite="Lax",
    )

    return response



def article_list(request):
    articles = Article.objects.filter(
        is_published=True,
        author__is_active=True
    )

    # 検索キーワードを取得
    keyword = request.GET.get("q", "").strip()

    # タイトルまたは本文を検索
    if keyword:
        keywords = keyword.split()

        for word in keywords:
            articles = articles.filter(
                Q(title__icontains=word) |
                Q(content__icontains=word)
            )

    articles = articles.order_by("-created_at")

    paginator = Paginator(articles, 16)
    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
        "articles": page_obj.object_list,
        "page_obj": page_obj,
        "has_next": page_obj.has_next(),
        "keyword": keyword,
    }

    if request.GET.get("partial") == "1":
        return render(
            request,
            "articles/_article_cards.html",
            context
        )

    return render(
        request,
        "articles/index.html",
        context
    )





def category_list(request, category_slug):
    category_names = {
        "piano": "ピアノ",
        "vocal": "ヴォーカル",
        "trumpet": "トランペット",
        "saxophone": "サキソフォン",
        "guitar": "ギター",
        "bigband": "ビッグバンド",
        "winds_other": "管楽器・その他",
        "vibraphone": "ヴィブラフォン",
        "bass": "ベース",
        "drums": "ドラムス",
        "other": "その他",
    }

    category_name = category_names.get(category_slug)

    if category_name is None:
        return HttpResponse(
            "カテゴリーが見つかりません。",
            status=404
        )

    # 選択されたサブカテゴリーを取得
    sub_category = request.GET.get(
        "sub_category",
        ""
    ).strip()

    # まずカテゴリー全体の記事を取得
    articles = Article.objects.filter(
    category=category_slug,
    is_published=True,
    author__is_active=True
)

    # サブカテゴリーが選択されている場合は絞り込む
    if sub_category:
        articles = articles.filter(
            sub_category=sub_category
        )

    articles = articles.order_by("-created_at")

    paginator = Paginator(articles, 16)
    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
        "articles": page_obj.object_list,
        "page_obj": page_obj,
        "category_name": category_name,
        "category_slug": category_slug,
        "sub_category": sub_category,
    }

    if request.GET.get("partial") == "1":
        return render(
            request,
            "articles/_category_article_cards.html",
            context
        )

    return render(
        request,
        "articles/category.html",
        context
    )




def genre_list(request, genre_slug):
    genre_names = {
        "standard": "スタンダード",
        "swing": "スウィング",
        "bebop": "ビバップ",
        "hard_bop": "ハード・バップ",
        "modal": "モード・ジャズ",
        "free": "フリー・ジャズ",
        "smooth": "スムース・ジャズ",
        "fusion": "フュージョン",
        "acid": "アシッド・ジャズ",
        "bossa_nova": "ボサノヴァ",
        "other": "その他",
    }

    genre_name = genre_names.get(genre_slug)

    if genre_name is None:
        return HttpResponse("ジャンルが見つかりません。", status=404)

    articles = Article.objects.filter(
        genre=genre_slug,
        is_published=True,
        author__is_active=True
    ).order_by("-created_at")

    paginator = Paginator(articles, 16)
    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
        "articles": page_obj.object_list,
        "page_obj": page_obj,
        "genre_name": genre_name,
        "genre_slug": genre_slug,
    }

    if request.GET.get("partial") == "1":
        return render(
            request,
            "articles/_genre_article_cards.html",
            context
        )

    return render(
        request,
        "articles/genre.html",
        context
    )




def article_detail(request, article_id):
    article = get_object_or_404(
        Article,
        id=article_id,
        is_published=True,
        author__is_active=True
    )

    # 記事の閲覧日時を記録
    ArticleView.objects.create(article=article)

    # 累計閲覧数を1増やす
    article.view_count += 1
    article.save(update_fields=["view_count"])

    error = ""

    # コメント・返信投稿処理
    if request.method == "POST":

        # 返信投稿の場合
        reply_to = request.POST.get("reply_to", "").strip()
        reply_content = request.POST.get("reply_content", "").strip()

        if reply_to:

            # ログインしていない場合
            if not request.user.is_authenticated:
                error = "ログインすると返信できます。"

            else:
                # 返信先のコメントを取得
                parent_comment = Comment.objects.filter(
                    id=reply_to,
                    article=article,
                    parent__isnull=True
                ).first()

                if parent_comment is None:
                    error = "返信先のコメントが見つかりません。"

                # 返信できる人か確認
                elif (
                    request.user != article.author
                    and request.user != parent_comment.user
                ):
                    error = "このコメントに返信する権限がありません。"

                elif not reply_content:
                    error = "返信内容を入力してください。"

                elif len(reply_content) > 1000:
                    error = "返信は1000文字以内で入力してください。"

                else:
                    # 返信を保存
                    Comment.objects.create(
                        article=article,
                        parent=parent_comment,
                        user=request.user,
                        user_was_registered=True,
                        name=request.user.username,
                        content=reply_content
                    )

                    # 保存後、記事詳細画面に戻る
                    if request.GET.get("from") == "my-articles":
                        return redirect(
                            f"/articles/{article.id}/?from=my-articles"
                        )

                    return redirect(f"/articles/{article.id}/")

        # 通常コメント投稿の場合
        else:
            name = request.POST.get("name", "").strip()
            content = request.POST.get("content", "").strip()

            # 入力チェック
            if not name:
                error = "お名前を入力してください。"
            elif not content:
                error = "コメントを入力してください。"
            elif len(name) > 50:
                error = "お名前は50文字以内で入力してください。"
            elif len(content) > 1000:
                error = "コメントは1000文字以内で入力してください。"
            else:
                Comment.objects.create(
                    article=article,
                    user=request.user if request.user.is_authenticated else None,
                    user_was_registered=request.user.is_authenticated,
                    name=name,
                    content=content
                )

                # 保存後、記事詳細画面に戻る
                if request.GET.get("from") == "my-articles":
                    return redirect(
                        f"/articles/{article.id}/?from=my-articles"
                    )

                return redirect(f"/articles/{article.id}/")

    # 親コメントのみ取得（返信は親コメントの下に表示）
    comments_queryset = Comment.objects.filter(
        article=article,
        parent__isnull=True
    ).order_by("-created_at").prefetch_related("replies")

    # コメントを10件ずつページング
    paginator = Paginator(comments_queryset, 10)
    page_obj = paginator.get_page(request.GET.get("page"))
    comments = page_obj.object_list

    return render(
        request,
        "articles/detail.html",
        {
            "article": article,
            "article_content": sanitize_article_content(
                article.content,
                allowed_image_urls={
                    image.image.url
                    for image in article.extra_images.all()
                    if image.image
                }
            ),
            "comments": comments,
            "page_obj": page_obj,
            "error": error,
            "from_my_articles": request.GET.get("from") == "my-articles",
            "own_article": (
                request.user.is_authenticated
                and request.user == article.author
            ),
        }
    )
    


@login_required
@require_http_methods(["GET"])
def artist_search(request):

    query = request.GET.get("q", "").strip()

    if not query:
        return JsonResponse({"artists": []})

    artists = Artist.objects.filter(
        Q(name__icontains=query)
        | Q(english_name__icontains=query)
        | Q(aliases__icontains=query)
    ).order_by("name").distinct()[:10]

    results = [
        {
            "id": artist.id,
            "name": artist.name,
            "english_name": artist.english_name,
            "aliases": artist.aliases,
        }
        for artist in artists
    ]

    return JsonResponse({
        "artists": results
    })




from django.db import transaction


@login_required
@require_POST
def artist_create(request):
    name = request.POST.get("name", "").strip()
    english_name = request.POST.get("english_name", "").strip()
    aliases = request.POST.get("aliases", "").strip()

    if not name:
        return JsonResponse({
            "error": "アーティスト名を入力してください。"
        }, status=400)

    if len(name) > 100 or len(english_name) > 100:
        return JsonResponse({
            "error": "アーティスト名と英語名は100文字以内で入力してください。"
        }, status=400)

    if len(aliases) > 2000:
        return JsonResponse({
            "error": "別名は2000文字以内で入力してください。"
        }, status=400)

    def normalize(value):
        return " ".join(value.split()).casefold()

    input_names = [name, english_name]

    if aliases:
        input_names.extend(
            alias.strip()
            for alias in aliases.split(",")
            if alias.strip()
        )

    input_names = {
        normalize(value)
        for value in input_names
        if value
    }

    with transaction.atomic():
        all_artists = list(
            Artist.objects.select_for_update().order_by("id")
        )

        matches = []

        for artist in all_artists:
            registered_names = [
                artist.name,
                artist.english_name,
            ]

            if artist.aliases:
                registered_names.extend(
                    alias.strip()
                    for alias in artist.aliases.split(",")
                    if alias.strip()
                )

            registered_names = {
                normalize(value)
                for value in registered_names
                if value
            }

            if registered_names.intersection(input_names):
                matches.append(artist)

        if matches:
            # 入力された名前と一致する登録を優先して残す
            keep = next(
                (
                    artist for artist in matches
                    if normalize(artist.name) == normalize(name)
                ),
                matches[0],
            )

            all_aliases = []

            for artist in matches:
                all_aliases.append(artist.name)
                all_aliases.append(artist.english_name)

                if artist.aliases:
                    all_aliases.extend(
                        alias.strip()
                        for alias in artist.aliases.split(",")
                        if alias.strip()
                    )

            all_aliases.extend([name, english_name])

            if aliases:
                all_aliases.extend(
                    alias.strip()
                    for alias in aliases.split(",")
                    if alias.strip()
                )

            # 既存の英語名が空欄の場合だけ入力値を設定
            if not keep.english_name and english_name:
                keep.english_name = english_name

            known_names = {
                normalize(keep.name),
                normalize(keep.english_name),
            }

            merged_aliases = []

            for alias in all_aliases:
                if not alias:
                    continue

                key = normalize(alias)

                if key not in known_names:
                    merged_aliases.append(alias)
                    known_names.add(key)

            keep.aliases = ", ".join(merged_aliases)

            # 重複登録の記事を引き継いでから削除
            for duplicate in matches:
                if duplicate.pk == keep.pk:
                    continue

                keep.articles.add(*duplicate.articles.all())
                duplicate.delete()

            keep.save(update_fields=[
                "english_name",
                "aliases",
            ])

            return JsonResponse({
                "id": keep.id,
                "name": keep.name,
                "english_name": keep.english_name,
                "created": False,
                "merged": len(matches) - 1,
            })

        artist = Artist.objects.create(
            name=name,
            english_name=english_name,
            aliases=aliases,
        )

        return JsonResponse({
            "id": artist.id,
            "name": artist.name,
            "english_name": artist.english_name,
            "created": True,
            "merged": 0,
        })



@login_required
def article_create(request):

    if request.method == "POST":

        title = request.POST["title"]

        raw_content = request.POST.get("content", "")

        try:
            content = validate_article_body_images(
                raw_content,
                request.user
            )
        except ValidationError as e:
            return render(
                request,
                "articles/form.html",
                {
                    "error": e.messages[0],
                    "hide_discovery_menu": True,
                }
            )

        genre = request.POST.get("genre", "other")
        category = request.POST.get("category", "other")
        sub_category = request.POST.get(
            "sub_category", ""
        ).strip()

        image = request.FILES.get("image")

        if image:
            try:
                image = process_uploaded_image(image, 2)
            except ValidationError as e:
                return render(
                    request,
                    "articles/form.html",
                    {
                        "error": e.messages[0],
                        "hide_discovery_menu": True,
                    }
                )

        youtube_url = request.POST.get(
            "youtube_url", ""
        ).strip()

        is_published = (
            request.POST.get("action") != "draft"
        )

        valid_categories = [
            "piano",
            "vocal",
            "trumpet",
            "saxophone",
            "guitar",
            "bigband",
            "winds_other",
            "vibraphone",
            "bass",
            "drums",
            "other",
        ]

        valid_genres = [
            "standard",
            "swing",
            "bebop",
            "hard_bop",
            "modal",
            "free",
            "smooth",
            "fusion",
            "acid",
            "bossa_nova",
            "other",
        ]

        if category not in valid_categories:
            category = "other"

        if genre not in valid_genres:
            genre = "other"

        article = Article.objects.create(
            author=request.user,
            title=title,
            content=content,
            genre=genre,
            category=category,
            sub_category=sub_category,
            image=image,
            youtube_url=youtube_url,
            is_published=is_published,
        )

        try:
            article.content = save_article_body_images(
                article,
                content,
                request.user
            )
            article.save(update_fields=["content"])

        except ValidationError as e:
            article.delete()

            return render(
                request,
                "articles/form.html",
                {
                    "error": e.messages[0],
                    "hide_discovery_menu": True,
                }
            )

        artist_ids = request.POST.getlist("artists")

        article.artists.set(
            Artist.objects.filter(id__in=artist_ids)
        )

        if article.is_published:
            return redirect("my_articles")

        return redirect("/my-articles/?status=draft")

    return render(
        request,
        "articles/form.html"
    )


def artist_detail(request, artist_id):

    artist = get_object_or_404(
        Artist,
        id=artist_id
    )

    articles = Article.objects.filter(
        artists=artist,
        is_published=True,
        author__is_active=True
    ).select_related(
        "author"
    ).order_by(
        "-created_at"
    )

    return render(
        request,
        "artists/detail.html",
        {
            "artist": artist,
            "articles": articles,
        }
    )


@login_required
def article_edit(request, article_id):
    article = get_object_or_404(
        Article,
        id=article_id,
        author=request.user
    )

    if request.method == "POST":

        raw_content = request.POST.get("content", "")

        try:
            content = validate_article_body_images(
                raw_content,
                request.user,
                article=article
            )
        except ValidationError as e:
            return render(
                request,
                "articles/form.html",
                {
                    "article": article,
                    "hide_discovery_menu": True,
                    "error": e.messages[0],
                }
            )

        image = request.FILES.get("image")

        if image:
            try:
                image = process_uploaded_image(image, 2)
            except ValidationError as e:
                return render(
                    request,
                    "articles/form.html",
                    {
                        "article": article,
                        "hide_discovery_menu": True,
                        "error": e.messages[0],
                    }
                )

        article.title = request.POST["title"]
        article.content = content

        genre = request.POST.get(
            "genre", article.genre
        )

        valid_genres = [
            "standard",
            "swing",
            "bebop",
            "hard_bop",
            "modal",
            "free",
            "smooth",
            "fusion",
            "acid",
            "bossa_nova",
            "other",
        ]

        if genre in valid_genres:
            article.genre = genre

        category = request.POST.get(
            "category", article.category
        )

        valid_categories = [
            "piano",
            "vocal",
            "trumpet",
            "saxophone",
            "guitar",
            "bigband",
            "winds_other",
            "vibraphone",
            "bass",
            "drums",
            "other",
        ]

        if category in valid_categories:
            article.category = category

        article.sub_category = request.POST.get(
            "sub_category",
            article.sub_category
        ).strip()

        article.youtube_url = request.POST.get(
            "youtube_url",
            article.youtube_url
        ).strip()

        if image:
            article.image = image

        action = request.POST.get("action", "publish")

        article.is_published = (action != "draft")

        article.save()

        try:
            article.content = save_article_body_images(
                article,
                content,
                request.user
            )
            article.save(update_fields=["content"])

        except ValidationError as e:
            return render(
                request,
                "articles/form.html",
                {
                    "article": article,
                    "hide_discovery_menu": True,
                    "error": e.messages[0],
                }
            )

        artist_ids = request.POST.getlist("artists")

        article.artists.set(
            Artist.objects.filter(id__in=artist_ids)
        )

        if article.is_published:
            return redirect(
                f"/articles/{article.id}/"
            )

        return redirect("/my-articles/?status=draft")

    return render(
        request,
        "articles/form.html",
        {
            "article": article,
            "hide_discovery_menu": True,
        }
    )




@login_required
def article_delete(request, article_id):

    article = get_object_or_404(
        Article,
        id=article_id
    )

    if article.author != request.user:
        return redirect("/")

    if request.method == "POST":

        article.delete()

        return redirect("/")

    return render(
        request,
        "articles/delete.html",
        {
            "article": article,
            "hide_discovery_menu": True,
        }
    )




def register(request):

    if request.method == "POST":

        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        if not username:
            return render(
                request,
                "articles/register.html",
                {"error": "ユーザー名を入力してください。"}
            )

        if not email:
            return render(
                request,
                "articles/register.html",
                {"error": "メールアドレスを入力してください。"}
            )

        if not password:
            return render(
                request,
                "articles/register.html",
                {"error": "パスワードを入力してください。"}
            )

        if User.objects.filter(username=username).exists():
            return render(
                request,
                "articles/register.html",
                {"error": "このユーザー名はすでに使用されています。"}
            )

        if User.objects.filter(email__iexact=email).exists():
            return render(
                request,
                "articles/register.html",
                {"error": "このメールアドレスはすでに登録されています。"}
            )

        new_user = User(username=username, email=email)

        try:
            validate_password(password, user=new_user)
        except ValidationError as e:
            return render(
                request,
                "articles/register.html",
                {"error": e.messages}
            )

        # 仮登録（メール認証が終わるまでログイン不可）
        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            is_active=False
        )

        try:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)

            verify_url = request.build_absolute_uri(
                reverse(
                    "verify_email",
                    kwargs={
                        "uidb64": uid,
                        "token": token,
                    }
                )
            )

            send_mail(
                subject="すきつな｜メールアドレスの確認",
                message=(
                    f"{username} 様\n\n"
                    "すきつなへのご登録ありがとうございます。\n\n"
                    "以下のリンクをクリックして、"
                    "メールアドレスの認証を完了してください。\n\n"
                    f"{verify_url}\n\n"
                    "このメールに心当たりがない場合は、"
                    "メールを破棄してください。\n\n"
                    "すきつな運営チーム"
                ),
                from_email=None,
                recipient_list=[email],
                fail_silently=False,
            )

        except Exception:
            logger.exception("メール認証メールの送信に失敗しました")

            return render(
                request,
                "articles/register.html",
                {"error": "認証メールを送信できませんでした。時間をおいて再度お試しください。"}
            )

        return render(
            request,
            "articles/register.html",
            {
                "message": (
                    "確認メールを送信しました。"
                    "メールに記載されたリンクをクリックして、"
                    "登録を完了してください。"
                )
            }
        )

    return render(
        request,
        "articles/register.html"
    )

def verify_email(request, uidb64, token):

    try:
        uid = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.get(pk=uid)

    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        return render(
            request,
            "articles/email_verification_error.html",
            {
                "error_message": "認証リンクが正しくありません。",
                "hide_discovery_menu": True,
            }
        )

    # 退会済みアカウントは認証させない
    if Profile.objects.filter(
        user=user,
        is_withdrawn=True
    ).exists():
        return render(
            request,
            "articles/email_verification_error.html",
            {
                "error_message": "このアカウントは退会済みのため、メール認証できません。",
                "hide_discovery_menu": True,
            }
        )

    if user.is_active:
        return render(
            request,
            "articles/email_verification_error.html",
            {
                "error_message": "このメールアドレスはすでに認証済みです。",
                "hide_discovery_menu": True,
            }
        )

    if default_token_generator.check_token(user, token):

        user.is_active = True
        user.save()

        try:
            send_mail(
                subject="すきつなへのご登録ありがとうございます",
                message=(
                    f"{user.username} 様\n\n"
                    "すきつなへのご登録ありがとうございます。\n\n"
                    "すきつなは、「好きでつながる。世界が広がる。」をテーマにしたコミュニティサイトです。\n\n"
                    "あなたの好きなことを投稿したり、ほかのユーザーの投稿を読んだりしながら、新しいつながりを見つけてみてください。\n\n"
                    "これから、すきつなをどうぞよろしくお願いいたします。\n\n"
                    "すきつな運営チーム"
                ),
                from_email=None,
                recipient_list=[user.email],
                fail_silently=False,
            )
        except Exception:
            logger.exception("登録完了メールの送信に失敗しました")

        return render(
            request,
            "articles/email_verified.html"
        )

    return render(
        request,
        "articles/email_verification_error.html",
        {
            "error_message": "認証リンクの有効期限が切れているか、無効です。",
            "hide_discovery_menu": True,
        }
    )

def resend_verification(request):

    message = ""

    if request.method == "POST":

        email = request.POST.get("email", "").strip().lower()

        email_hash = hashlib.sha256(
            email.encode("utf-8")
        ).hexdigest()

        cache_key = f"resend_verification_{email_hash}"

        # 60秒以内の再送を制限
        if cache.add(cache_key, True, timeout=60):

            user = User.objects.filter(
                email__iexact=email,
                is_active=False
            ).exclude(
                profile__is_withdrawn=True
            ).first()

            if user:

                try:
                    uid = urlsafe_base64_encode(force_bytes(user.pk))
                    token = default_token_generator.make_token(user)

                    verify_url = request.build_absolute_uri(
                        reverse(
                            "verify_email",
                            kwargs={
                                "uidb64": uid,
                                "token": token,
                            }
                        )
                    )

                    send_mail(
                        subject="すきつな｜メールアドレスの確認",
                        message=(
                            f"{user.username} 様\n\n"
                            "すきつなへのご登録ありがとうございます。\n\n"
                            "以下のリンクをクリックして、"
                            "メールアドレスの認証を完了してください。\n\n"
                            f"{verify_url}\n\n"
                            "すきつな運営チーム"
                        ),
                        from_email=None,
                        recipient_list=[user.email],
                        fail_silently=False,
                    )

                except Exception:
                    logger.exception("認証メールの再送に失敗しました")

        message = (
            "該当するアカウントがある場合は、"
            "認証メールを送信しました。メールをご確認ください。"
        )

    return render(
        request,
        "articles/resend_verification.html",
        {
            "message": message,
            "hide_discovery_menu": True,
        }
    )




def login_view(request):

    if request.method == "POST":

        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        user = authenticate(
            request,
            username=username,
            password=password
        )

        if user is not None:
            login(request, user)
            return redirect("my_articles")

        # ログイン失敗時のメッセージ
        existing_user = User.objects.filter(
            username=username
        ).first()

        if existing_user and Profile.objects.filter(
            user=existing_user,
            is_withdrawn=True
        ).exists():
            error = "このアカウントは退会済みです。ログインすることはできません。"

        elif existing_user and not existing_user.is_active:
            error = "メールアドレスの認証が完了していません。認証メールをご確認ください。"

        elif existing_user is None:
            error = "ユーザー名が間違っています。"

        else:
            error = "パスワードが間違っています。"

        return render(
            request,
            "articles/login.html",
            {"error": error}
        )

    return render(
        request,
        "articles/login.html"
    )



def logout_view(request):

    logout(request)

    return redirect("/")




def user_list(request):
    if request.method == "POST":
        if request.POST.get("action") == "logout":
            request.session.pop("can_view_user_list", None)
            return redirect("/private-users/")

        password = request.POST.get("password", "")
        expected_password = os.environ.get(
            "DJANGO_USER_LIST_PASSWORD", ""
        )

        if expected_password and password == expected_password:
            request.session["can_view_user_list"] = True
            users = User.objects.all().order_by("-date_joined")
            return render(
                request,
                "articles/user_list.html",
                {"users": users}
            )

        return render(
            request,
            "articles/user_list_password.html",
            {"error": "パスワードが違います。"}
        )

    if request.session.get("can_view_user_list"):
        users = User.objects.all().order_by("-date_joined")
        return render(
            request,
            "articles/user_list.html",
            {"users": users}
        )

    return render(
        request,
        "articles/user_list_password.html",
        {"error": ""}
    )

# プライバシーポリシー
def privacy(request):
    return render(request, "articles/privacy.html")


# 利用規約
def terms(request):
    return render(request, "articles/terms.html")


# このサイトについて
def about(request):
    return render(request, "articles/about.html")



# お問い合わせ
def contact(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        email = request.POST.get("email", "").strip()
        message = request.POST.get("message", "").strip()

        if not name or not email or not message:
            return render(
                request,
                "articles/contact.html",
                {"error": "すべての項目を入力してください。"},
            )

        if len(name) > 100 or len(email) > 254 or len(message) > 5000:
            return render(
                request,
                "articles/contact.html",
                {"error": "入力できる文字数を超えています。"},
            )

        # 確認画面から入力画面に戻る
        if request.POST.get("back") == "yes":
            return render(
                request,
                "articles/contact.html",
                {
                    "name": name,
                    "email": email,
                    "message": message,
                },
            )

        # 確認画面からの最終送信
        if request.POST.get("confirm") == "yes":
            try:

                # ① 運営者への通知メール
                EmailMessage(
                    subject=f"【すきつな】お問い合わせ：{name}",
                    body=(
                        f"すきつなにお問い合わせが届きました。\n\n"
                        f"お名前：{name}\n"
                        f"メールアドレス：{email}\n\n"
                        f"お問い合わせ内容：\n{message}\n\n"
                        "すきつな運営チーム"
                    ),
                    from_email=None,
                    to=["sukitsuna.info@gmail.com"],
                    headers={"Reply-To": email},
                ).send(fail_silently=False)
                
                # ② お問い合わせした人への自動返信メール
                try:
                    send_mail(
                        subject="【すきつな】お問い合わせを受け付けました",
                        message=(
                            f"{name} 様\n\n"
                            "お問い合わせいただき、ありがとうございます。\n\n"
                            "このメールは、すきつなのお問い合わせフォームから"
                            "送信された内容を受け付けたことをお知らせする"
                            "自動返信メールです。\n\n"
                            "以下の内容でお問い合わせを受け付けました。\n\n"
                            "━━━━━━━━━━━━━━━━━━\n\n"
                            f"お名前：{name}\n\n"
                            f"お問い合わせ内容：\n{message}\n\n"
                            "━━━━━━━━━━━━━━━━━━\n\n"
                            "内容を確認のうえ、必要に応じて"
                            "運営チームよりご連絡いたします。\n\n"
                            "今後とも「すきつな」をよろしくお願いいたします。\n\n"
                            "すきつな運営チーム\n"
                            "好きでつながる。世界が広がる。\n\n"
                            "※このメールは自動送信です。"
                        ),
                        from_email=None,
                        recipient_list=[email],
                        fail_silently=False,
                    )

                except Exception:
                    logger.exception(
                        "お問い合わせ自動返信メールの送信に失敗しました"
                    )

         

                # 送信成功
                return render(
                    request,
                    "articles/contact.html",
                    {
                        "success": (
                            "お問い合わせを送信しました。"
                            "ありがとうございます。"
                        ),
                        "clear_form": True,
                    },
                )

            except Exception:
                logger.exception(
                    "お問い合わせメールの送信に失敗しました"
                )

                # 送信失敗時は入力内容を残す
                return render(
                    request,
                    "articles/contact.html",
                    {
                        "error": (
                            "送信に失敗しました。"
                            "時間をおいて再度お試しください。"
                        ),
                        "name": name,
                        "email": email,
                        "message": message,
                    },
                )

        # 最初の送信では、メールを送らず確認画面を表示
        return render(
            request,
            "articles/contact_confirm.html",
            {
                "name": name,
                "email": email,
                "message": message,
            },
        )

    return render(
        request,
        "articles/contact.html",
    )
 



# ご利用ガイド
def guide(request):
    return render(request, "articles/guide.html")

# 提携・協力について
def partnership(request):
    return render(request, "articles/partnership.html")

# 運営者について
def operator(request):
    return render(request, "articles/operator.html")


def my_articles(request):
    if not request.user.is_authenticated:
        return redirect("/login/")

    profile, created = Profile.objects.get_or_create(
        user=request.user
    )

    follower_count = Follow.objects.filter(
    following=request.user,
    follower__is_active=True
    ).count()

    following_count = Follow.objects.filter(
    follower=request.user,
    following__is_active=True
    ).count()

    status = request.GET.get("status", "published")

    articles = Article.objects.filter(
        author=request.user
    )

    if status == "draft":
        articles = articles.filter(
            is_published=False
        )
    else:
        status = "published"
        articles = articles.filter(
            is_published=True
        )

    articles = articles.order_by("-created_at")

    paginator = Paginator(articles, 12)
    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
        "articles": page_obj.object_list,
        "page_obj": page_obj,
        "has_next": page_obj.has_next(),
        "profile": profile,
        "follower_count": follower_count,
        "following_count": following_count,
        "page_title": f"{request.user.username}さんの投稿",
        "status": status,
    }

    if request.GET.get("partial") == "1":
        return render(
            request,
            "articles/_my_article_cards.html",
            context
        )

    
    return render(
    request,
    "articles/my_articles.html",
    context
      )






@login_required
def profile_edit(request):
    profile, created = Profile.objects.get_or_create(
        user=request.user
    )

    if request.method == "POST":
        profile.introduction = request.POST.get(
            "introduction", ""
        ).strip()

        profile.favorite_things = request.POST.get(
            "favorite_things", ""
        ).strip()

        profile.website_url = request.POST.get(
            "website_url", ""
        ).strip()

        profile.x_url = request.POST.get(
            "x_url", ""
        ).strip()

        profile.instagram_url = request.POST.get(
            "instagram_url", ""
        ).strip()

        profile.youtube_url = request.POST.get(
            "youtube_url", ""
        ).strip()

        image = request.FILES.get("image")

        if image:
            try:
                image = process_uploaded_image(image, 1)
            except ValidationError as e:
                return render(
                    request,
                    "articles/profile_edit.html",
                    {
                        "profile": profile,
                        "error": e.messages[0],
                    }
                )

            profile.image = image

        profile.save()

        return redirect("my_articles")

    return render(
        request,
        "articles/profile_edit.html",
        {"profile": profile}
    )




def public_profile(request, username):
    profile_user = get_object_or_404(
    User,
    username=username,
    is_active=True
)

    profile = Profile.objects.filter(
        user=profile_user
    ).first()

    articles = Article.objects.filter(
        author=profile_user,
        is_published=True
    ).order_by("-created_at")

    follower_count = Follow.objects.filter(
    following=profile_user,
    follower__is_active=True
    ).count()

    following_count = Follow.objects.filter(
    follower=profile_user,
    following__is_active=True
    ).count()

    paginator = Paginator(articles, 8)

    page_obj = paginator.get_page(
        request.GET.get("page", 1)
    )

    context = {
    "profile_user": profile_user,
    "profile": profile,
    "follower_count": follower_count,
    "following_count": following_count,
    "articles": page_obj.object_list,
    "page_obj": page_obj,
    "has_next": page_obj.has_next(),
    "is_following": (
        request.user.is_authenticated
        and Follow.objects.filter(
            follower=request.user,
            following=profile_user
        ).exists()
    ),
}

    if request.GET.get("partial") == "1":
        return render(
            request,
            "articles/_public_profile_cards.html",
            context
        )

    return render(
        request,
        "articles/public_profile.html",
        context
    )




# パスワード再設定メールの送信
def password_reset_request(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip()

        users = User.objects.filter(
            email__iexact=email,
            is_active=True,
        )

        for user in users:
            if not user.has_usable_password():
                continue

            try:
                uid = urlsafe_base64_encode(
                    force_bytes(user.pk)
                )

                token = default_token_generator.make_token(user)

                reset_url = request.build_absolute_uri(
                    reverse(
                        "password_reset_confirm",
                        kwargs={
                            "uidb64": uid,
                            "token": token,
                        },
                    )
                )

                send_mail(
                    subject="すきつな：パスワード再設定",
                    message=(
                        f"{user.username} 様\n\n"
                        "パスワード再設定のリクエストを受け付けました。\n"
                        "次のリンクから、新しいパスワードを設定してください。\n\n"
                        f"{reset_url}\n\n"
                        "このメールに心当たりがない場合は、"
                        "このメールを無視してください。\n"
                        "このリンクには有効期限があります。"
                    ),
                    from_email=None,
                    recipient_list=[user.email],
                    fail_silently=False,
                )

            except Exception:
                logger.exception(
                    "パスワード再設定メールの送信に失敗しました"
                )

        return redirect("password_reset_done")

    return render(
        request,
        "articles/password_reset_form.html",
        {
            "hide_discovery_menu": True,
        }
    )


# メール送信後の案内画面
def password_reset_done(request):
    return render(
        request,
        "articles/password_reset_done.html",
    )


# 新しいパスワードを設定
def password_reset_confirm(request, uidb64, token):
    user = None
    validlink = False

    try:
        uid = urlsafe_base64_decode(uidb64).decode()

        user = User.objects.get(
            pk=uid,
            is_active=True,
        )

    except (
        TypeError,
        ValueError,
        OverflowError,
        User.DoesNotExist,
    ):
        user = None

    if (
        user is not None
        and default_token_generator.check_token(user, token)
    ):
        validlink = True

        if request.method == "POST":
            form = SetPasswordForm(user, request.POST)

            if form.is_valid():
                form.save()
                return redirect("password_reset_complete")
        else:
            form = SetPasswordForm(user)

    else:
        form = None

    return render(
        request,
        "articles/password_reset_confirm.html",
        {
            "validlink": validlink,
            "form": form,
        },
    )


# パスワード変更完了画面
def password_reset_complete(request):
    return render(
        request,
        "articles/password_reset_complete.html",
    )





def article_ranking(request):
    articles = Article.objects.filter(
        is_published=True,
        author__is_active=True
    ).order_by(
        "-view_count",
        "-created_at"
    )[:10]

    context = {
        "articles": articles,
        "ranking_title": "総合ランキング",
    }

    return render(
        request,
        "articles/ranking_list.html",
        context
    )



def genre_ranking_index(request):
    return redirect(
        "genre_ranking",
        genre_slug="standard"
    )


def genre_ranking(request, genre_slug):
    articles = Article.objects.filter(
        genre=genre_slug,
        is_published=True,
        author__is_active=True
    ).order_by(
        "-view_count",
        "-created_at"
    )[:10]

    genre_name = dict(
        Article.GENRE_CHOICES
    ).get(genre_slug, "ジャンル別")

    context = {
        "articles": articles,
        "ranking_title": f"{genre_name}ランキング",
        "selected_genre": genre_slug,
        "genre_choices": Article.GENRE_CHOICES,
    }

    return render(
        request,
        "articles/genre_ranking.html",
        context
    )





def category_ranking(request, category_slug):
    sub_categories = {
        "piano": ["ソロ", "デュオ", "トリオ", "その他"],
        "vocal": ["男性", "女性", "デュエット", "グループ", "その他"],
        "trumpet": ["その他"],
        "saxophone": ["ソプラノ", "アルト", "テナー", "バリトン", "その他"],
        "guitar": ["その他"],
        "bigband": ["その他"],
        "winds_other": ["フルート", "トロンボーン", "クラリネット", "ハーモニカ", "その他"],
        "vibraphone": ["その他"],
        "bass": ["その他"],
        "drums": ["その他"],
        "other": ["その他"],
    }

    category_name = dict(
        Article.CATEGORY_CHOICES
    ).get(category_slug)

    if category_name is None:
        return HttpResponse(
            "カテゴリーが見つかりません。",
            status=404
        )

    selected_sub_category = request.GET.get(
        "sub_category", ""
    ).strip()

    articles = Article.objects.filter(
        category=category_slug,
        is_published=True,
        author__is_active=True
    )

    if selected_sub_category in sub_categories.get(category_slug, []):
        articles = articles.filter(
            sub_category=selected_sub_category
        )
    else:
        selected_sub_category = ""

    articles = articles.order_by(
        "-view_count",
        "-created_at"
    )[:10]

    context = {
        "articles": articles,
        "ranking_title": (
            f"{category_name}ランキング"
            if not selected_sub_category
            else f"{category_name}・{selected_sub_category}ランキング"
        ),
        "selected_category": category_slug,
        "category_choices": Article.CATEGORY_CHOICES,
        "sub_category_choices": sub_categories.get(category_slug, []),
        "selected_sub_category": selected_sub_category,
    }

    return render(
        request,
        "articles/category_ranking.html",
        context
    )




def recent_ranking(request):
    # 7日前の日時を取得
    since = timezone.now() - timedelta(days=7)

    # 直近7日間のいいね数を集計
    articles = Article.objects.filter(
        is_published=True,
        author__is_active=True
    ).annotate(
        recent_like_count=Count(
            "likes",
            filter=Q(likes__created_at__gte=since)
        )
    ).filter(
        recent_like_count__gt=0
    ).order_by(
        "-recent_like_count",
        "-created_at"
    )

    # 最近人気のベスト10を表示
    articles = articles[:10]

    return render(
        request,
        "articles/recent_ranking.html",
        {
            "articles": articles,
            "ranking_title": "最近人気の記事",
        }
    )


# 退会について
def withdrawal(request):
    return render(request, "articles/withdrawal.html")

# 退会の最終確認画面
@login_required
def withdrawal_confirm_page(request):
    return render(request, "articles/withdrawal_confirm.html")
    
# 退会処理
@login_required
@require_POST
def withdrawal_confirm(request):
    user = request.user
    password = request.POST.get("password", "")

    if not user.check_password(password):
        return render(
            request,
            "articles/withdrawal.html",
            {"withdrawal_error": "パスワードが正しくありません。"}
        )

    # 退会完了メールを送信
    try:
        send_mail(
            subject="【すきつな】退会手続きが完了しました",
            message=(
                f"{user.username} 様\n\n"
                "このたびは、「すきつな」の退会手続きが完了しました。\n\n"
                "これまで「すきつな」をご利用いただき、"
                "ありがとうございました。\n\n"
                "またいつかご利用いただける日がありましたら、"
                "心よりお待ちしております。\n\n"
                "すきつな運営チーム\n"
                "好きでつながる。世界が広がる。\n\n"
                "※このメールは自動送信です。"
            ),
            from_email=None,
            recipient_list=[user.email],
            fail_silently=False,
        )

    except Exception:
        logger.exception("退会完了メールの送信に失敗しました")

    # アカウントを退会済みにする
    user.is_active = False

    profile, created = Profile.objects.get_or_create(user=user)
    profile.is_withdrawn = True
    profile.save(update_fields=["is_withdrawn"])

    user.save(update_fields=["is_active"])

    logout(request)

    return render(
    request,
    "articles/withdrawal_complete.html"
    )


@login_required
@require_POST
def follow_user(request, username):
    target_user = get_object_or_404(
        User,
        username=username
    )

    # 自分自身はフォローできない
    if request.user == target_user:
        return redirect(
            "public_profile",
            username=username
        )

    # すでにフォローしている場合は重複登録しない
    Follow.objects.get_or_create(
        follower=request.user,
        following=target_user
    )

    return redirect(
        "public_profile",
        username=username
    )


@login_required
@require_POST
def unfollow_user(request, username):
    target_user = get_object_or_404(
        User,
        username=username
    )

    # 自分自身はフォロー解除の対象にしない
    if request.user == target_user:
        return redirect(
            "public_profile",
            username=username
        )

    # フォロー関係を削除する
    Follow.objects.filter(
        follower=request.user,
        following=target_user
    ).delete()

    return redirect(
        "public_profile",
        username=username
    )


def follower_list(request, username):
    profile_user = get_object_or_404(
        User,
        username=username
    )

    follows = Follow.objects.filter(
        following=profile_user,
        follower__is_active=True
    ).select_related("follower").order_by("-created_at")

    paginator = Paginator(follows, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    followers = [
        follow.follower
        for follow in page_obj.object_list
    ]

    context = {
        "profile_user": profile_user,
        "followers": followers,
        "page_obj": page_obj,
    }

    return render(
        request,
        "articles/follower_list.html",
        context
    )


def following_list(request, username):
    profile_user = get_object_or_404(
        User,
        username=username
    )

    follows = Follow.objects.filter(
        follower=profile_user,
        following__is_active=True
    ).select_related("following").order_by("-created_at")

    paginator = Paginator(follows, 20)
    page_obj = paginator.get_page(request.GET.get("page"))

    following_users = [
        follow.following
        for follow in page_obj.object_list
    ]

    context = {
        "profile_user": profile_user,
        "following_users": following_users,
        "page_obj": page_obj,
    }

    return render(
        request,
        "articles/following_list.html",
        context
    )


# 共通エラーページ
from django.template.loader import get_template


def common_error_page(request, status_code):
    template = get_template("errors/error.html")

    return HttpResponse(
        template.render({}),
        status=status_code
    )


# 400エラー
def custom_400(request, exception):
    return common_error_page(request, 400)


# 403エラー
def custom_403(request, exception):
    return common_error_page(request, 403)
# CSRFエラー
def custom_csrf_failure(request, reason=""):
    return common_error_page(request, 403)


# 404エラー
def custom_404(request, exception):
    return common_error_page(request, 404)


# 500エラー
def custom_500(request):

    try:
        send_mail(
            subject="【すきつな】500エラーが発生しました",
            message=(
                "すきつなで500エラーが発生しました。\n\n"
                f"アクセス先：{request.path}\n"
                f"メソッド：{request.method}\n\n"
                "サーバーのログを確認してください。"
            ),
            from_email=None,
            recipient_list=["sukitsuna.info@gmail.com"],
            fail_silently=False,
        )

    except Exception:
        logging.exception("500エラー通知メールの送信に失敗しました")

    return common_error_page(request, 500)



@login_required
@require_POST
def ai_article_assistant(request):
    """記事作成AIアシスタント"""

    api_key = os.environ.get("OPENAI_API_KEY")

    if not api_key:
        return JsonResponse(
            {"error": "AI機能は現在準備中です。"},
            status=503
        )

    action = request.POST.get("action", "").strip()
    prompt = request.POST.get("prompt", "").strip()[:1000]
    title = request.POST.get("title", "").strip()[:200]
    content = request.POST.get("content", "").strip()[:10000]

    instructions = {
        "title": (
            "あなたは日本語の記事編集者です。"
            "入力された情報をもとに、魅力的な記事タイトルを"
            "5個提案してください。"
        ),
        "generate": (
            "あなたは日本語の記事作成アシスタントです。"
            "入力されたキーワードや指示をもとに、"
            "初心者にも読みやすい記事本文を作成してください。"
        ),
        "improve": (
            "あなたは日本語の文章編集者です。"
            "元の意味や書き手の意図を保ちながら、"
            "読みやすく自然な文章に改善してください。"
        ),
        "proofread": (
            "あなたは日本語の校正者です。"
            "誤字脱字、不自然な表現、文法の誤りを確認し、"
            "修正した文章を提示してください。"
        ),
    }

    if action not in instructions:
        return JsonResponse(
            {"error": "無効な操作です。"},
            status=400
        )

    if action in ["improve", "proofread"] and not content:
        return JsonResponse(
            {"error": "文章を入力してください。"},
            status=400
        )

    if action in ["title", "generate"] and not (
        prompt or title or content
    ):
        return JsonResponse(
            {"error": "キーワードなどを入力してください。"},
            status=400
        )

    user_input = (
        f"記事タイトル：{title}\n\n"
        f"指示・キーワード：{prompt}\n\n"
        f"記事本文：{content}"
    )

    today = timezone.localdate()

    # 1日3回までの利用制限
    usage_count = AIUsage.objects.filter(
        user=request.user,
        created_at__date=today
    ).count()

    if usage_count >= 3:
        return JsonResponse(
            {"error": "本日のAI利用回数は3回までです。"},
            status=429
        )

    # 利用履歴を記録
    usage = AIUsage.objects.create(
        user=request.user
    )

    try:
        client = OpenAI(api_key=api_key)

        response = client.responses.create(
            model=os.environ.get(
                "OPENAI_MODEL",
                "gpt-6-luna"
            ),
            instructions=instructions[action],
            input=user_input,
            max_output_tokens=1200,
        )

        result = response.output_text.strip()

        if not result:
            raise ValueError("AIから回答が返されませんでした。")

        return JsonResponse({
            "result": result,
            "remaining": 2 - usage_count,
        })

    except Exception:
        # 失敗した場合は利用回数を戻す
        usage.delete()

        logging.exception(
            "AI記事アシスタントでエラーが発生しました"
        )

        return JsonResponse(
            {"error": "AIの処理に失敗しました。時間をおいて再度お試しください。"},
            status=502
        )
















