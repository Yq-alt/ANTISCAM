import logging
import json
import requests
import base64
import uuid
import tempfile
import os
import cv2
import numpy as np
from PIL import Image
import io
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import (
    Application,
    MessageHandler,
    filters,
    ContextTypes,
    CommandHandler,
    ConversationHandler,
)

# КЛЮЧИ
TELEGRAM_TOKEN = "8495449274:AAHenC9mUa_XkLKMo-vcBnjfZ0bGNhkoInc"
GIGACHAT_CLIENT_ID = "019b46cc-c8d1-7a25-8ff0-852d7f997483"
GIGACHAT_CLIENT_SECRET = "610f7e42-e979-49c7-b6d9-eae35095086b"
GIGACHAT_SCOPE = "GIGACHAT_API_PERS"

# URL для GigaChat
AUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
API_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"

# Состояния бота
CHOOSING, COLLECTING_MESSAGES, COLLECTING_PHOTOS, WAITING_FOR_ANALYSIS = range(4)

# Глобальные переменные
user_sessions = {}
gigachat_token = None

# Инициализируем EasyOCR reader (делаем один раз при запуске)
try:
    import easyocr
    reader = easyocr.Reader(['ru', 'en'])  # Русский и английский
    logging.info("✅ EasyOCR инициализирован")
except Exception as e:
    logging.error(f"❌ Ошибка инициализации EasyOCR: {e}")
    reader = None

# Системный промпт для анализа
SYSTEM_PROMPT = """Ты - эксперт по психологии влияния, кибербезопасности и мошенническим схемам.
Твоя задача - проанализировать предоставленный текст (переписку) на предмет признаков мошенничества.

Проанализируй весь предоставленный текст целиком, как единый диалог.
Обрати внимание на:
1. Паттерны давления и срочности
2. Попытки манипуляции через эмоции
3. Противоречия в информации
4. Просьбы о конфиденциальности или уходе с платформы
5. Финансовые схемы и обещания нереальной выгоды
6. Личные вопросы, сбор информации
7. Неясности и недостающую информацию

Ответ дай ТОЛЬКО в формате JSON:
{
  "is_risky": true/false,
  "risk_level": "low"/"medium"/"high",
  "red_flags": ["список конкретных флагов из текста"],
  "analysis": "развернутый анализ на русском языке, объясняющий почему это подозрительно",
  "clarifying_questions": [
    "5-7 уточняющих вопросов, которые пользователь может задать собеседнику, чтобы прояснить ситуацию",
    "вопросы должны быть конкретными и основанными на анализе текста",
    "фокусироваться на непонятных моментах и противоречиях"
  ]
}

Будь конкретен в анализе, указывай цитаты или примеры из текста."""

# ========== ОСНОВНЫЕ ФУНКЦИИ ==========

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /start"""
    user = update.effective_user
    
    # Очищаем предыдущие данные пользователя
    if 'user_data' in context.chat_data:
        if user.id in context.chat_data['user_data']:
            del context.chat_data['user_data'][user.id]
    
    welcome_text = (
        f"Привет, {user.first_name}! 👋\n\n"
        "Я бот, который поможет тебе, если вдруг ты чуешь подвох во время какой-либо сделки.\n\n"
        "📋 **Выберите способ анализа:**"
    )
    
    # Создаем кнопки для выбора режима
    keyboard = [
        [KeyboardButton("📨 Пересылка сообщений")],
        [KeyboardButton("🖼️ Фото/скриншот")],
        [KeyboardButton("❓ Помощь")]
    ]
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True, one_time_keyboard=False)
    
    await update.message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode='Markdown')
    logging.info(f"Пользователь {user.id} запустил бота")
    
    return CHOOSING


async def choose_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик выбора режима анализа"""
    user_choice = update.message.text
    user_id = update.effective_user.id
    
    # Инициализируем хранилище для данного пользователя
    if 'user_data' not in context.chat_data:
        context.chat_data['user_data'] = {}
    
    if user_id not in context.chat_data['user_data']:
        context.chat_data['user_data'][user_id] = {
            'messages': [],
            'photos': [],
            'mode': None,
            'collected_texts': []  # Для текстов из фото/сообщений
        }
    
    user_data = context.chat_data['user_data'][user_id]
    
    if user_choice == "📨 Пересылка сообщений":
        user_data['mode'] = 'messages'
        user_data['collected_texts'] = []  # Очищаем предыдущие данные
        
        reply_text = (
            "📨 **Режим пересылки сообщений**\n\n"
            "1. Пересылайте мне сообщения от потенциального мошенника\n"
            "2. Можно пересылать по одному или несколько сразу\n"
            "3. Можно просто копировать и вставлять текст\n"
            "4. Когда все сообщения собраны, нажмите кнопку **📊 Анализ**\n\n"
            "_Я соберу все тексты и проанализирую их как единый диалог._"
        )
        
        keyboard = [
            [KeyboardButton("📊 Анализ")],
            [KeyboardButton("❌ Отмена")]
        ]
        
    elif user_choice == "🖼️ Фото/скриншот":
        user_data['mode'] = 'photos'
        user_data['photos'] = []
        user_data['collected_texts'] = []
        
        reply_text = (
            "🖼️ **Режим анализа фото/скриншотов**\n\n"
            "1. Отправляйте мне скриншоты переписки\n"
            "2. Бот автоматически распознает текст с фото\n"
            "3. Если распознавание не сработает, можно ввести текст вручную\n"
            "4. Когда все фото собраны, нажмите кнопку **📊 Анализ**\n\n"
            "📸 _Рекомендации для фото:_\n"
            "• Делайте четкие скриншоты\n"
            "• Текст должен быть хорошо виден\n"
            "• Избегайте бликов и затемнений"
        )
        
        keyboard = [
            [KeyboardButton("📊 Анализ")],
            [KeyboardButton("❌ Отмена")]
        ]
        
    elif user_choice == "❓ Помощь":
        reply_text = (
            "🤖 **Помощь по использованию бота**\n\n"
            "**📨 Режим пересылки сообщений:**\n"
            "- Пересылайте сообщения из подозрительной переписки\n"
            "- Бот соберет все тексты и проанализирует их вместе\n\n"
            "**🖼️ Режим фото/скриншотов:**\n"
            "- Отправляйте скриншоты переписки\n"
            "- Бот автоматически распознает текст\n"
            "- Если не получится, можно ввести текст вручную\n\n"
            "**После анализа вы получите:**\n"
            "✅ Вердикт (риск/безопасно)\n"
            "✅ Уровень риска (низкий/средний/высокий)\n"
            "✅ Список красных флагов\n"
            "✅ Краткое обоснование\n"
            "✅ Персонализированные вопросы для собеседника\n"
            "✅ Возможность получить развернутый анализ\n\n"
            "**Команды:**\n"
            "/start - начать заново\n"
            "/help - эта справка"
        )
        
        keyboard = [
            [KeyboardButton("📨 Пересылка сообщений")],
            [KeyboardButton("🖼️ Фото/скриншот")]
        ]
        
        reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        await update.message.reply_text(reply_text, reply_markup=reply_markup, parse_mode='Markdown')
        return CHOOSING
    
    else:
        await update.message.reply_text("Пожалуйста, выберите один из предложенных вариантов.")
        return CHOOSING
    
    reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
    await update.message.reply_text(reply_text, reply_markup=reply_markup, parse_mode='Markdown')
    
    # Возвращаем соответствующее состояние
    if user_data['mode'] == 'messages':
        return COLLECTING_MESSAGES
    else:
        return COLLECTING_PHOTOS


async def collect_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сбор пересланных сообщений"""
    user_id = update.effective_user.id
    
    if 'user_data' not in context.chat_data or user_id not in context.chat_data['user_data']:
        await update.message.reply_text("❌ Ошибка. Начните заново с /start")
        return ConversationHandler.END
    
    user_data = context.chat_data['user_data'][user_id]
    
    # Если нажата кнопка "Анализ"
    if update.message.text == "📊 Анализ":
        if not user_data['collected_texts']:
            await update.message.reply_text(
                "❌ Вы не отправили ни одного сообщения для анализа.\n"
                "Отправьте хотя бы одно сообщение.",
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("📊 Анализ")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
            return COLLECTING_MESSAGES
        
        # Запускаем анализ
        await update.message.reply_text("🔍 Анализирую собранные сообщения...")
        await perform_analysis(update, context, user_data['collected_texts'], mode='messages')
        
        # Очищаем данные
        user_data['collected_texts'] = []
        return ConversationHandler.END
    
    # Если нажата кнопка "Отмена"
    elif update.message.text == "❌ Отмена":
        user_data['collected_texts'] = []
        await update.message.reply_text("❌ Анализ отменен. Начните заново с /start")
        return ConversationHandler.END
    
    # Если пришло сообщение (текст или пересланное)
    else:
        # Сохраняем текст сообщения
        text_to_save = ""
        
        if update.message.text:
            text_to_save = update.message.text
        elif update.message.caption:
            text_to_save = update.message.caption
        elif update.message.forward_from or update.message.forward_from_chat:
            # Это пересланное сообщение
            if update.message.text:
                text_to_save = update.message.text
            elif update.message.caption:
                text_to_save = update.message.caption
            else:
                text_to_save = "[Пересланное сообщение без текста]"
        
        if text_to_save:
            user_data['collected_texts'].append(text_to_save)
            
            # Подтверждаем получение
            count = len(user_data['collected_texts'])
            reply_text = (
                f"✅ Сообщение #{count} сохранено.\n"
                f"Всего собрано: {count} сообщений.\n\n"
                f"Текст: {text_to_save[:100]}{'...' if len(text_to_save) > 100 else ''}"
            )
            
            await update.message.reply_text(
                reply_text,
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("📊 Анализ")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
        else:
            await update.message.reply_text(
                "❌ Не удалось получить текст из сообщения.\n"
                "Пожалуйста, отправьте текстовое сообщение.",
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("📊 Анализ")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
        
        return COLLECTING_MESSAGES


async def extract_text_from_photo(update: Update, context: ContextTypes.DEFAULT_TYPE, file_id):
    """Распознавание текста с фото через EasyOCR"""
    global reader
    
    if reader is None:
        logging.error("EasyOCR не инициализирован")
        return None
    
    try:
        # 1. Скачиваем фото из Telegram
        bot = context.bot
        photo_file = await bot.get_file(file_id)
        
        # Создаем временный файл
        with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp_file:
            temp_path = tmp_file.name
        
        try:
            # Скачиваем фото
            await photo_file.download_to_drive(temp_path)
            
            # 2. Читаем изображение с помощью OpenCV
            image = cv2.imread(temp_path)
            
            if image is None:
                logging.error("Не удалось загрузить изображение")
                return None
            
            # 3. Улучшаем изображение для лучшего распознавания
            # Конвертируем в grayscale
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            
            # Применяем threshold для улучшения контраста
            _, processed = cv2.threshold(gray, 150, 255, cv2.THRESH_BINARY)
            
            # 4. Сохраняем обработанное изображение для OCR
            processed_path = temp_path.replace('.jpg', '_processed.jpg')
            cv2.imwrite(processed_path, processed)
            
            # 5. Распознаем текст с помощью EasyOCR
            results = reader.readtext(
                processed_path,
                paragraph=True,  # Группируем в параграфы
                detail=0,  # Возвращаем только текст
                width_ths=0.5,  # Порог объединения по ширине
                height_ths=0.5  # Порог объединения по высоте
            )
            
            # 6. Обрабатываем результаты
            if results:
                # Объединяем все распознанные блоки
                full_text = "\n".join([str(r) for r in results if r])
                
                # Убираем лишние пробелы и пустые строки
                lines = [line.strip() for line in full_text.split('\n') if line.strip()]
                cleaned_text = "\n".join(lines)
                
                if cleaned_text and len(cleaned_text) > 5:  # Минимум 5 символов
                    logging.info(f"✅ Распознано {len(cleaned_text)} символов с фото")
                    
                    # Добавляем заголовок для контекста
                    final_text = f"📸 Текст с фото:\n{cleaned_text}"
                    
                    return final_text
                else:
                    logging.warning("Мало текста распознано на фото")
                    return None
            else:
                logging.warning("EasyOCR не нашел текст на изображении")
                
                # Пробуем альтернативный метод с другими параметрами
                results_detailed = reader.readtext(
                    processed_path,
                    paragraph=False,
                    detail=1
                )
                
                if results_detailed:
                    # Собираем текст из bounding boxes
                    texts = []
                    for (bbox, text, prob) in results_detailed:
                        if prob > 0.3:  # Порог уверенности 30%
                            texts.append(text)
                    
                    if texts:
                        alternative_text = " ".join(texts)
                        return f"📸 Текст с фото (низкая уверенность):\n{alternative_text}"
                
                return None
                
        finally:
            # 7. Удаляем временные файлы
            try:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
                if os.path.exists(processed_path):
                    os.unlink(processed_path)
            except:
                pass
                
    except Exception as e:
        logging.error(f"❌ Ошибка при распознавании текста с фото: {e}", exc_info=True)
        return None


async def extract_text_from_photo_advanced(update: Update, context: ContextTypes.DEFAULT_TYPE, file_id):
    """Продвинутое распознавание текста с несколькими методами"""
    global reader
    
    try:
        bot = context.bot
        photo_file = await bot.get_file(file_id)
        
        with tempfile.NamedTemporaryFile(suffix='.jpg', delete=False) as tmp_file:
            temp_path = tmp_file.name
        
        try:
            await photo_file.download_to_drive(temp_path)
            
            # Пробуем несколько методов обработки изображения
            methods_texts = []
            
            # Метод 1: Оригинальное изображение
            results1 = reader.readtext(temp_path, paragraph=True, detail=0)
            if results1:
                methods_texts.append(("Оригинал", "\n".join(results1)))
            
            # Метод 2: Grayscale
            image = cv2.imread(temp_path)
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
            gray_path = temp_path.replace('.jpg', '_gray.jpg')
            cv2.imwrite(gray_path, gray)
            
            results2 = reader.readtext(gray_path, paragraph=True, detail=0)
            if results2:
                methods_texts.append(("Grayscale", "\n".join(results2)))
            
            # Метод 3: Adaptive threshold
            adaptive = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, 
                                           cv2.THRESH_BINARY, 11, 2)
            adaptive_path = temp_path.replace('.jpg', '_adaptive.jpg')
            cv2.imwrite(adaptive_path, adaptive)
            
            results3 = reader.readtext(adaptive_path, paragraph=True, detail=0)
            if results3:
                methods_texts.append(("Adaptive", "\n".join(results3)))
            
            # Выбираем лучший результат (с наибольшим количеством текста)
            best_method = None
            best_text = ""
            
            for method_name, text in methods_texts:
                if len(text) > len(best_text):
                    best_text = text
                    best_method = method_name
            
            # Очистка временных файлов
            for path in [gray_path, adaptive_path]:
                try:
                    if os.path.exists(path):
                        os.unlink(path)
                except:
                    pass
            
            if best_text and len(best_text.strip()) > 10:
                logging.info(f"✅ Лучший метод: {best_method}, символов: {len(best_text)}")
                return f"📸 Текст с фото ({best_method}):\n{best_text.strip()}"
            else:
                return None
                
        finally:
            try:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)
            except:
                pass
                
    except Exception as e:
        logging.error(f"Ошибка в продвинутом распознавании: {e}")
        return None


async def collect_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сбор фотографий с улучшенным распознаванием"""
    user_id = update.effective_user.id
    
    if 'user_data' not in context.chat_data or user_id not in context.chat_data['user_data']:
        await update.message.reply_text("❌ Ошибка. Начните заново с /start")
        return ConversationHandler.END
    
    user_data = context.chat_data['user_data'][user_id]
    
    # Если нажата кнопка "Анализ"
    if update.message.text == "📊 Анализ":
        if not user_data['photos']:
            await update.message.reply_text(
                "❌ Вы не отправили ни одного фото для анализа.",
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("📊 Анализ")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
            return COLLECTING_PHOTOS
        
        # Анализируем фото
        await update.message.reply_text("🔍 Распознаю текст на фото...")
        
        all_texts = []
        successful = 0
        
        for i, photo_info in enumerate(user_data['photos']):
            # Отправляем статус для каждого фото
            if len(user_data['photos']) > 1:
                await update.message.reply_text(f"Обрабатываю фото {i+1} из {len(user_data['photos'])}...")
            
            # Пробуем продвинутый метод
            photo_text = await extract_text_from_photo_advanced(update, context, photo_info['file_id'])
            
            if not photo_text:
                # Пробуем простой метод
                photo_text = await extract_text_from_photo(update, context, photo_info['file_id'])
            
            if photo_text:
                all_texts.append(photo_text)
                successful += 1
        
        # Формируем результат
        if successful > 0:
            status_text = (
                f"✅ Распознано: {successful} из {len(user_data['photos'])} фото\n"
                f"📝 Символов: {sum(len(t) for t in all_texts)}\n\n"
                "Запускаю анализ на мошенничество..."
            )
            await update.message.reply_text(status_text)
            
            await perform_analysis(update, context, all_texts, mode='photos')
        else:
            # Если ничего не распозналось
            await update.message.reply_text(
                "❌ Не удалось распознать текст на фото.\n\n"
                "Возможные причины:\n"
                "• Слишком мелкий текст\n"
                "• Нестандартный шрифт\n"
                "• Текст на темном фоне\n\n"
                "Попробуйте:\n"
                "1. Сделать скриншот с увеличением\n"
                "2. Выделить только область с текстом\n"
                "3. Ввести текст вручную",
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("✏️ Ввести текст вручную")],
                    [KeyboardButton("📸 Попробовать еще раз")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
            return WAITING_FOR_ANALYSIS
        
        # Очищаем данные
        user_data['photos'] = []
        return ConversationHandler.END
    
    # Если нажата кнопка "Отмена"
    elif update.message.text == "❌ Отмена":
        user_data['photos'] = []
        await update.message.reply_text("❌ Анализ отменен. Начните заново с /start")
        return ConversationHandler.END
    
    # Если пришло фото
    elif update.message.photo:
        # Сохраняем информацию о фото
        photo = update.message.photo[-1]  # Берем самую качественную версию
        user_data['photos'].append({
            'file_id': photo.file_id,
            'file_unique_id': photo.file_unique_id,
            'caption': update.message.caption or ''
        })
        
        # Подтверждаем получение
        count = len(user_data['photos'])
        await update.message.reply_text(
            f"✅ Фото #{count} сохранено.\n"
            f"Всего собрано: {count} фото.\n\n"
            f"Нажмите '📊 Анализ' когда все фото будут отправлены.",
            reply_markup=ReplyKeyboardMarkup([
                [KeyboardButton("📊 Анализ")],
                [KeyboardButton("❌ Отмена")]
            ], resize_keyboard=True)
        )
        
        return COLLECTING_PHOTOS
    
    else:
        await update.message.reply_text(
            "Пожалуйста, отправьте фото или нажмите одну из кнопок.",
            reply_markup=ReplyKeyboardMarkup([
                [KeyboardButton("📊 Анализ")],
                [KeyboardButton("❌ Отмена")]
            ], resize_keyboard=True)
        )
        return COLLECTING_PHOTOS


async def collect_text_from_photos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сбор текста с фото (ручной ввод или fallback)"""
    user_id = update.effective_user.id
    
    if 'user_data' not in context.chat_data or user_id not in context.chat_data['user_data']:
        await update.message.reply_text("❌ Ошибка. Начните заново с /start")
        return ConversationHandler.END
    
    user_data = context.chat_data['user_data'][user_id]
    
    # Если нажата кнопка "Ввести текст вручную"
    if update.message.text == "✏️ Ввести текст вручную":
        await update.message.reply_text(
            "📝 Введите текст с фото:\n"
            "(можно вводить частями, я соберу все вместе)",
            reply_markup=ReplyKeyboardMarkup([
                [KeyboardButton("✅ Готово, начать анализ")],
                [KeyboardButton("❌ Отмена")]
            ], resize_keyboard=True)
        )
        user_data['collected_texts'] = []
        return WAITING_FOR_ANALYSIS
    
    # Если нажата кнопка "Готово, начать анализ"
    elif update.message.text == "✅ Готово, начать анализ":
        if not user_data['collected_texts']:
            await update.message.reply_text(
                "❌ Вы не ввели текст для анализа.\n"
                "Пожалуйста, введите текст с фото.",
                reply_markup=ReplyKeyboardMarkup([
                    [KeyboardButton("✅ Готово, начать анализ")],
                    [KeyboardButton("❌ Отмена")]
                ], resize_keyboard=True)
            )
            return WAITING_FOR_ANALYSIS
        
        # Запускаем анализ
        await update.message.reply_text("🔍 Анализирую введенный текст...")
        await perform_analysis(update, context, user_data['collected_texts'], mode='photos')
        
        # Очищаем данные
        user_data['photos'] = []
        user_data['collected_texts'] = []
        return ConversationHandler.END
    
    # Если нажата кнопка "Отмена"
    elif update.message.text == "❌ Отмена":
        user_data['photos'] = []
        user_data['collected_texts'] = []
        await update.message.reply_text("❌ Анализ отменен. Начните заново с /start")
        return ConversationHandler.END
    
    # Если пришел текст (пользователь вводит текст с фото)
    else:
        text_to_save = update.message.text
        user_data['collected_texts'].append(text_to_save)
        
        # Подтверждаем получение
        total_chars = sum(len(text) for text in user_data['collected_texts'])
        await update.message.reply_text(
            f"✅ Текст сохранен.\n"
            f"Символов введено: {total_chars}\n"
            f"Фото приложено: {len(user_data['photos'])}\n\n"
            f"Продолжайте вводить текст или нажмите '✅ Готово, начать анализ'",
            reply_markup=ReplyKeyboardMarkup([
                [KeyboardButton("✅ Готово, начать анализ")],
                [KeyboardButton("❌ Отмена")]
            ], resize_keyboard=True)
        )
        
        return WAITING_FOR_ANALYSIS


async def retry_photo_recognition(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Повторная попытка распознавания фото"""
    return await collect_photos(update, context)


async def perform_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE, texts, mode='messages'):
    """Основная функция анализа"""
    user_id = update.effective_user.id
    
    # Объединяем все тексты в один
    combined_text = "\n---\n".join(texts)
    
    # Анализируем через GigaChat
    analysis = await analyze_text_with_gigachat(combined_text, user_id)
    
    if analysis:
        # Сохраняем анализ для этого пользователя
        if 'analysis_results' not in context.chat_data:
            context.chat_data['analysis_results'] = {}
        
        context.chat_data['analysis_results'][user_id] = {
            'analysis': analysis,
            'original_texts': texts,
            'mode': mode,
            'clarifying_questions': analysis.get('clarifying_questions', [])
        }
        
        # Основной вердикт
        if analysis.get("is_risky", False):
            risk_emoji = {"low": "🟡", "medium": "🟠", "high": "🔴"}.get(analysis.get("risk_level", "low"), "⚪")
            
            main_verdict = (
                f"{risk_emoji} <b>ВНИМАНИЕ! Обнаружены признаки мошенничества</b>\n\n"
                f"<b>Уровень риска:</b> {analysis.get('risk_level', 'неизвестно').upper()}\n"
                f"<b>Красные флаги:</b>\n"
            )
            
            for i, flag in enumerate(analysis.get('red_flags', []), 1):
                main_verdict += f"{i}. {flag}\n"
            
            main_verdict += (
                f"\n<b>Анализ:</b>\n"
                f"{analysis.get('analysis', '')}\n\n"
                f"<b>Рекомендация:</b>\n"
                f"• Прекратите общение\n"
                f"• Не переводите деньги\n"
                f"• Не сообщайте личные данные\n"
                f"• Обратитесь в поддержку платформы"
            )
        else:
            main_verdict = (
                "✅ <b>ПОДОЗРИТЕЛЬНЫХ СИГНАЛОВ НЕ ОБНАРУЖЕНО</b>\n\n"
                "<i>Однако сохраняйте бдительность:</i>\n"
                "• Всегда проверяйте информацию из нескольких источников\n"
                "• Не переводите деньги незнакомцам\n"
                "• Используйте официальные площадки для сделок\n"
                "• Включайте двухфакторную аутентификацию"
            )
        
        await update.message.reply_text(main_verdict, parse_mode='HTML')
        
        # Кнопки для дополнительной информации
        keyboard = [
            [KeyboardButton("📋 Развернутый анализ")],
            [KeyboardButton("❓ Уточняющие вопросы")],
            [KeyboardButton("🔄 Новый анализ")]
        ]
        reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        
        await update.message.reply_text(
            "📊 <b>Что дальше?</b>\n"
            "Вы можете получить подробный анализ или персонализированные вопросы для собеседника.",
            reply_markup=reply_markup,
            parse_mode='HTML'
        )
        
    else:
        await update.message.reply_text(
            "❌ Произошла ошибка при анализе.\n"
            "Попробуйте еще раз или обратитесь к администратору."
        )


async def detailed_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Развернутый анализ"""
    user_id = update.effective_user.id
    
    if ('analysis_results' in context.chat_data and 
        user_id in context.chat_data['analysis_results']):
        
        result = context.chat_data['analysis_results'][user_id]
        analysis = result['analysis']
        
        # Формируем подробный отчет
        detailed_text = (
            "📋 <b>РАЗВЕРНУТЫЙ АНАЛИЗ</b>\n\n"
            f"<b>Режим анализа:</b> {'Сообщения' if result['mode'] == 'messages' else 'Фото'}\n"
            f"<b>Общий риск:</b> {analysis.get('risk_level', 'неизвестно').upper()}\n"
            f"<b>Обнаружено флагов:</b> {len(analysis.get('red_flags', []))}\n\n"
        )
        
        if analysis.get('red_flags'):
            detailed_text += "<b>Подробности по каждому флагу:</b>\n"
            for i, flag in enumerate(analysis.get('red_flags', []), 1):
                detailed_text += f"\n<b>{i}. {flag}</b>\n"
                # Здесь можно добавить пояснения для каждого типа флага
                if "срочность" in flag.lower() or "давление" in flag.lower():
                    detailed_text += "   _Мошенники создают искусственный дефицит времени, чтобы вы приняли необдуманное решение._\n"
                elif "деньги" in flag.lower() or "перевод" in flag.lower():
                    detailed_text += "   _Финансовые операции с незнакомцами всегда рискованны._\n"
                elif "конфиденциальность" in flag.lower():
                    detailed_text += "   _Настоящие сделки прозрачны, секретность часто скрывает мошенничество._\n"
        
        detailed_text += f"\n<b>Полный анализ:</b>\n{analysis.get('analysis', 'Нет данных')}"
        
        # Добавляем статистику
        total_text = "\n---\n".join(result['original_texts'])
        char_count = len(total_text)
        word_count = len(total_text.split())
        
        detailed_text += (
            f"\n\n<b>Статистика анализа:</b>\n"
            f"• Проанализировано сообщений: {len(result['original_texts'])}\n"
            f"• Всего символов: {char_count}\n"
            f"• Всего слов: {word_count}"
        )
        
        # Добавляем вопросы если они есть
        clarifying_questions = result.get('clarifying_questions', [])
        if clarifying_questions:
            detailed_text += "\n\n<b>📝 Рекомендуемые уточняющие вопросы:</b>\n"
            for i, question in enumerate(clarifying_questions[:5], 1):  # Показываем первые 5
                detailed_text += f"\n{i}. {question}"
            
            if len(clarifying_questions) > 5:
                detailed_text += f"\n\n... и еще {len(clarifying_questions) - 5} вопросов"
        
        await update.message.reply_text(detailed_text, parse_mode='HTML')
        
        # Кнопка для перехода к вопросам
        if clarifying_questions:
            keyboard = [[KeyboardButton("❓ Уточняющие вопросы")]]
            reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            await update.message.reply_text(
                "Нажмите для просмотра всех вопросов",
                reply_markup=reply_markup
            )
    else:
        await update.message.reply_text(
            "❌ Нет данных для развернутого анализа.\n"
            "Сначала проведите анализ через /start"
        )


async def clarifying_questions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Персонализированные уточняющие вопросы на основе анализа"""
    user_id = update.effective_user.id
    
    if ('analysis_results' in context.chat_data and 
        user_id in context.chat_data['analysis_results']):
        
        result = context.chat_data['analysis_results'][user_id]
        questions = result.get('clarifying_questions', [])
        
        if questions:
            # Формируем сообщение с вопросами
            questions_text = (
                "🎯 <b>УТОЧНЯЮЩИЕ ВОПРОСЫ ДЛЯ СОБЕСЕДНИКА</b>\n\n"
                "<i>Эти вопросы помогут прояснить ситуацию и выявить возможные несоответствия:</i>\n\n"
            )
            
            for i, question in enumerate(questions, 1):
                questions_text += f"{i}. {question}\n"
            
            questions_text += (
                "\n💡 <b>Как использовать:</b>\n"
                "1. Задайте эти вопросы в том же порядке\n"
                "2. Обращайте внимание на уклончивые ответы\n"
                "3. Фиксируйте противоречия\n"
                "4. Не торопитесь с решениями\n\n"
                "⚠️ <b>Если собеседник:</b>\n"
                "• Избегает прямых ответов\n"
                "• Злится на вопросы\n"
                "• Давит на срочность\n"
                "• Противоречит сам себе\n\n"
                "<b>...это серьезный красный флаг!</b>"
            )
            
            # Кнопки для действий
            keyboard = [
                [KeyboardButton("📝 Задать еще вопросы")],
                [KeyboardButton("📊 Вернуться к результатам")],
                [KeyboardButton("🔄 Новый анализ")]
            ]
            reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
            
            await update.message.reply_text(questions_text, parse_mode='HTML')
            await update.message.reply_text(
                "Вы можете сгенерировать дополнительные вопросы или вернуться к результатам.",
                reply_markup=reply_markup
            )
        else:
            # Если вопросы не были сгенерированы, используем общие
            await generate_more_questions(update, context)
    else:
        await update.message.reply_text(
            "❌ Нет данных для генерации вопросов.\n"
            "Сначала проведите анализ через /start"
        )


async def generate_more_questions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Генерация дополнительных вопросов на основе текста"""
    user_id = update.effective_user.id
    
    if ('analysis_results' in context.chat_data and 
        user_id in context.chat_data['analysis_results']):
        
        result = context.chat_data['analysis_results'][user_id]
        original_text = "\n---\n".join(result['original_texts'])
        
        # Генерируем вопросы через GigaChat
        prompt = f"""На основе этого текста диалога сгенерируй 5-7 уточняющих вопросов, которые помогут выявить мошенничество:
        
{original_text[:2000]}  # Ограничиваем длину

Вопросы должны быть:
1. Конкретными и относящимися к тексту
2. Направленными на выявление противоречий
3. Помогающими проверить информацию
4. Сформулированными нейтрально, без обвинений
5. Сфокусированными на недостающей информации

Верни только список вопросов, каждый с новой строки."""
        
        try:
            # Используем GigaChat для генерации вопросов
            response = await generate_with_gigachat(prompt, user_id)
            
            if response:
                questions = [q.strip() for q in response.split('\n') if q.strip()]
                
                # Сохраняем новые вопросы
                if 'clarifying_questions' not in result:
                    result['clarifying_questions'] = []
                result['clarifying_questions'].extend(questions)
                
                # Показываем пользователю
                questions_text = "🔍 <b>ДОПОЛНИТЕЛЬНЫЕ ВОПРОСЫ</b>\n\n"
                for i, question in enumerate(questions, 1):
                    questions_text += f"{i}. {question}\n"
                
                await update.message.reply_text(questions_text, parse_mode='HTML')
            else:
                await fallback_questions(update, context)
                
        except Exception as e:
            logging.error(f"Ошибка генерации вопросов: {e}")
            await fallback_questions(update, context)
    else:
        await fallback_questions(update, context)


async def fallback_questions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Запасные вопросы, если не удалось сгенерировать персонализированные"""
    user_id = update.effective_user.id
    
    # База общих вопросов в зависимости от типа риска
    if ('analysis_results' in context.chat_data and 
        user_id in context.chat_data['analysis_results']):
        
        result = context.chat_data['analysis_results'][user_id]
        risk_level = result['analysis'].get('risk_level', 'low')
        
        if risk_level in ['high', 'medium']:
            questions = [
                "Можете предоставить официальные документы, подтверждающие вашу деятельность?",
                "Почему операцию нужно проводить так срочно?",
                "Можно ли провести сделку через официальную площадку с эскортом?",
                "Какие гарантии вы предоставляете?",
                "Можно ли связаться с вашими предыдущими клиентами?",
                "Почему вы просите перейти в другой мессенджер?",
                "Можете объяснить, почему сумма так выгодна для меня?"
            ]
        else:
            questions = [
                "Можете рассказать подробнее о деталях сделки?",
                "Есть ли у вас отзывы или рекомендации?",
                "Как давно вы занимаетесь этой деятельностью?",
                "Можем ли мы использовать официальный договор?",
                "Какие у вас есть сертификаты или лицензии?",
                "Почему вы выбрали именно такой способ оплаты?",
                "Что произойдет, если я передумаю?"
            ]
    else:
        questions = [
            "Можете предоставить больше информации о себе/компании?",
            "Почему это предложение такое выгодное?",
            "Какие гарантии вы предоставляете?",
            "Можно ли провести сделку через официальную площадку?",
            "Есть ли у вас отзывы от других клиентов?",
            "Почему так важно сделать это быстро?",
            "Что будет, если что-то пойдет не так?"
        ]
    
    questions_text = "📝 <b>ОБЩИЕ УТОЧНЯЮЩИЕ ВОПРОСЫ</b>\n\n"
    for i, question in enumerate(questions, 1):
        questions_text += f"{i}. {question}\n"
    
    await update.message.reply_text(questions_text, parse_mode='HTML')


async def generate_with_gigachat(prompt, user_id):
    """Вспомогательная функция для генерации через GigaChat"""
    global gigachat_token
    
    if not gigachat_token:
        if not get_gigachat_token():
            return None
    
    try:
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': f'Bearer {gigachat_token}'
        }
        
        payload = {
            "model": "GigaChat",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.7,  # Более креативный для вопросов
            "max_tokens": 500,
        }
        
        response = requests.post(API_URL, headers=headers, json=payload, verify=False, timeout=30)
        
        if response.status_code == 200:
            result = response.json()
            return result['choices'][0]['message']['content']
        else:
            return None
            
    except Exception as e:
        logging.error(f"Ошибка генерации вопросов GigaChat: {e}")
        return None


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /help"""
    help_text = (
        "🤖 <b>Помощь по использованию бота</b>\n\n"
        "<b>Основные команды:</b>\n"
        "/start - начать анализ\n"
        "/help - эта справка\n\n"
        
        "<b>Как работает анализ:</b>\n"
        "1. Выберите режим (сообщения или фото)\n"
        "2. Соберите все подозрительные сообщения\n"
        "3. Нажмите 'Анализ'\n"
        "4. Получите вердикт и рекомендации\n\n"
        
        "<b>Что анализирует бот:</b>\n"
        "• Признаки мошеннических схем\n"
        "• Психологические манипуляции\n"
        "• Финансовые риски\n"
        "• Противоречия в информации\n\n"
        
        "<b>Важно помнить:</b>\n"
        "• Бот не дает 100% гарантии\n"
        "• Всегда проверяйте информацию\n"
        "• Не переводите деньги незнакомцам\n"
        "• Используйте официальные платформы"
    )
    
    await update.message.reply_text(help_text, parse_mode='HTML')


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена текущей операции"""
    user_id = update.effective_user.id
    
    # Очищаем данные пользователя
    if 'user_data' in context.chat_data and user_id in context.chat_data['user_data']:
        del context.chat_data['user_data'][user_id]
    
    await update.message.reply_text(
        "❌ Операция отменена.\n"
        "Используйте /start для начала нового анализа.",
        reply_markup=ReplyKeyboardMarkup([
            [KeyboardButton("/start")]
        ], resize_keyboard=True)
    )
    
    return ConversationHandler.END


async def handle_new_analysis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик кнопки 'Новый анализ'"""
    return await start_command(update, context)


async def handle_back_to_results(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик кнопки 'Вернуться к результатам'"""
    user_id = update.effective_user.id
    
    if ('analysis_results' in context.chat_data and 
        user_id in context.chat_data['analysis_results']):
        
        # Показываем кнопки для работы с результатами
        keyboard = [
            [KeyboardButton("📋 Развернутый анализ")],
            [KeyboardButton("❓ Уточняющие вопросы")],
            [KeyboardButton("🔄 Новый анализ")]
        ]
        reply_markup = ReplyKeyboardMarkup(keyboard, resize_keyboard=True)
        
        await update.message.reply_text(
            "📊 <b>Результаты анализа доступны</b>\n"
            "Выберите дальнейшее действие:",
            reply_markup=reply_markup,
            parse_mode='HTML'
        )
    else:
        await update.message.reply_text(
            "❌ Результаты анализа не найдены.\n"
            "Начните новый анализ с /start"
        )


# ========== GIGACHAT API ФУНКЦИИ ==========

def get_gigachat_token():
    """Получение токена доступа GigaChat"""
    global gigachat_token
    
    try:
        rquid = str(uuid.uuid4())
        auth_string = f"{GIGACHAT_CLIENT_ID}:{GIGACHAT_CLIENT_SECRET}"
        auth_base64 = base64.b64encode(auth_string.encode('ascii')).decode('ascii')
        
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Accept': 'application/json',
            'Authorization': f'Basic {auth_base64}',
            'RqUID': rquid,
        }
        
        data = f'scope={GIGACHAT_SCOPE}'
        
        response = requests.post(AUTH_URL, headers=headers, data=data, verify=False, timeout=30)
        
        if response.status_code == 200:
            token_data = response.json()
            gigachat_token = token_data.get('access_token')
            logging.info(f"✅ Токен GigaChat получен")
            return gigachat_token
        else:
            logging.error(f"❌ Ошибка получения токена: {response.status_code}")
            logging.error(f"Ответ: {response.text}")
            return None
    except Exception as e:
        logging.error(f"❌ Исключение при получении токена: {e}")
        return None


async def analyze_text_with_gigachat(text, user_id):
    """Анализ текста через GigaChat API"""
    global gigachat_token
    
    # Добавляем сообщение в историю
    if user_id not in user_sessions:
        user_sessions[user_id] = []
    
    # Для анализа используем только текущий текст (не историю)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Проанализируй этот текст на признаки мошенничества:\n\n{text}"}
    ]
    
    # Если токена нет, получаем новый
    if not gigachat_token:
        if not get_gigachat_token():
            return None
    
    try:
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': f'Bearer {gigachat_token}'
        }
        
        payload = {
            "model": "GigaChat",
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 2000,
        }
        
        response = requests.post(API_URL, headers=headers, json=payload, verify=False, timeout=60)
        
        if response.status_code == 200:
            result = response.json()
            content = result['choices'][0]['message']['content']
            
            # Пытаемся распарсить JSON
            try:
                # Очищаем ответ от возможных форматирований
                content_clean = content.strip()
                
                # Удаляем обратные кавычки если есть
                if content_clean.startswith('```json'):
                    content_clean = content_clean[7:]
                if content_clean.startswith('```'):
                    content_clean = content_clean[3:]
                if content_clean.endswith('```'):
                    content_clean = content_clean[:-3]
                
                content_clean = content_clean.strip()
                
                # Парсим JSON
                parsed = json.loads(content_clean)
                
                # Валидация структуры
                required_keys = ['is_risky', 'risk_level', 'red_flags', 'analysis', 'clarifying_questions']
                if not all(key in parsed for key in required_keys):
                    logging.warning(f"Неполная структура JSON: {parsed.keys()}")
                    # Создаем дефолтную структуру
                    parsed = {
                        "is_risky": False,
                        "risk_level": "low",
                        "red_flags": ["Не удалось проанализировать структуру ответа"],
                        "analysis": content[:500] if len(content) > 500 else content,
                        "clarifying_questions": [
                            "Можете предоставить больше информации?",
                            "Почему это предложение такое выгодное?",
                            "Какие гарантии вы предоставляете?"
                        ]
                    }
                
                return parsed
                
            except json.JSONDecodeError as e:
                logging.error(f"Ошибка парсинга JSON: {e}")
                logging.error(f"Содержимое ответа: {content[:500]}")
                
                # Пробуем найти JSON в тексте
                import re
                json_match = re.search(r'\{.*\}', content, re.DOTALL)
                if json_match:
                    try:
                        parsed = json.loads(json_match.group())
                        # Добавляем questions если их нет
                        if 'clarifying_questions' not in parsed:
                            parsed['clarifying_questions'] = [
                                "Можете предоставить больше информации?",
                                "Почему операция такая срочная?",
                                "Какие есть гарантии?"
                            ]
                        return parsed
                    except:
                        pass
                
                # Возвращаем дефолтный ответ
                return {
                    "is_risky": False,
                    "risk_level": "low",
                    "red_flags": ["Ошибка обработки ответа нейросети"],
                    "analysis": "Не удалось обработать ответ системы анализа. Попробуйте еще раз.",
                    "clarifying_questions": [
                        "Можете рассказать подробнее о деталях?",
                        "Почему это предложение такое выгодное?",
                        "Какие гарантии вы предоставляете?"
                    ]
                }
                
        elif response.status_code == 401:
            # Токен истек, получаем новый
            logging.info("Токен истек, обновляем...")
            if get_gigachat_token():
                # Повторяем запрос с новым токеном
                return await analyze_text_with_gigachat(text, user_id)
            else:
                return None
        else:
            logging.error(f"Ошибка GigaChat API: {response.status_code}")
            logging.error(f"Ответ: {response.text}")
            return None
            
    except Exception as e:
        logging.error(f"Исключение при обращении к GigaChat: {e}")
        return None


# ========== MAIN ФУНКЦИЯ ==========

def main():
    """Запуск бота"""
    # Настройка логирования
    logging.basicConfig(
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        level=logging.INFO,
        handlers=[
            logging.FileHandler('bot.log', encoding='utf-8'),
            logging.StreamHandler()
        ]
    )
    
    logging.info("=" * 50)
    logging.info("Запуск AntiScam бота...")
    logging.info("=" * 50)
    
    # Получаем токен GigaChat
    if not get_gigachat_token():
        logging.error("❌ Не удалось получить токен GigaChat. Проверьте учетные данные.")
        return
    
    # Создаем приложение
    application = Application.builder().token(TELEGRAM_TOKEN).build()
    
    # Создаем ConversationHandler для диалога
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start_command)],
        states={
            CHOOSING: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, choose_mode)
            ],
            COLLECTING_MESSAGES: [
                MessageHandler(
                    filters.TEXT | filters.FORWARDED,
                    collect_messages
                )
            ],
            COLLECTING_PHOTOS: [
                MessageHandler(
                    filters.PHOTO | filters.TEXT,
                    collect_photos
                )
            ],
            WAITING_FOR_ANALYSIS: [
                MessageHandler(
                    filters.TEXT,
                    collect_text_from_photos
                )
            ]
        },
        fallbacks=[
            CommandHandler('cancel', cancel),
            CommandHandler('start', start_command),
            CommandHandler('help', help_command)
        ],
        allow_reentry=True
    )
    
    # Добавляем ConversationHandler
    application.add_handler(conv_handler)
    
    # Добавляем обработчики команд
    application.add_handler(CommandHandler('help', help_command))
    
    # Обработчики дополнительных кнопок
    application.add_handler(MessageHandler(
        filters.Regex('^(📋 Развернутый анализ)$'), 
        detailed_analysis
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(❓ Уточняющие вопросы)$'), 
        clarifying_questions
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(📝 Задать еще вопросы)$'), 
        generate_more_questions
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(🔄 Новый анализ)$'), 
        handle_new_analysis
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(📊 Вернуться к результатам)$'), 
        handle_back_to_results
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(✏️ Ввести текст вручную)$'), 
        collect_text_from_photos
    ))
    application.add_handler(MessageHandler(
        filters.Regex('^(📸 Попробовать еще раз)$'), 
        retry_photo_recognition
    ))
    
    # Запускаем бота
    logging.info("✅ Бот успешно запущен!")
    logging.info("Ожидание сообщений...")
    
    try:
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    except Exception as e:
        logging.error(f"❌ Ошибка при запуске бота: {e}")
    finally:
        logging.info("Бот остановлен")


if __name__ == '__main__':
    main()
