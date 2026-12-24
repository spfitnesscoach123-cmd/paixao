from pydantic import BaseModel, Field, EmailStr, ValidationError
from enum import Enum
from fastapi import APIRouter, HTTPException, Depends, status, File, UploadFile, Form, Header, Query, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.responses import HTMLResponse, JSONResponse
from bson import ObjectId
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
import os
import hmac
import logging
import statistics
import math
import uuid
import asyncio
import json
import csv
import bcrypt
import jwt
import httpx

from config import (
    db, load_engine, client,
    SECRET_KEY, ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES,
    ACWR_METRIC_TO_ENGINE_FIELD, ANALYSIS_METRIC_TO_ENGINE,
    EMERGENT_AVAILABLE, logger, MAX_DEVICES_PER_USER,
    REVENUECAT_WEBHOOK_SECRET, REVENUECAT_SECRET_KEY
)
from dependencies import get_current_user, security, hash_password, verify_password, create_access_token, PyObjectId
from models.shared import *

try:
    from emergentintegrations.llm.chat import LlmChat, UserMessage
except ImportError:
    LlmChat = None
    UserMessage = None


router = APIRouter(tags=["Subscriptions"])

@router.get("/subscription/plans")
async def get_subscription_plans(lang: str = "pt", region: str = "BR"):
    """Get all available subscription plans with regional pricing"""
    plans = []
    is_brazil = region.upper() == "BR"
    is_portuguese = lang.lower() in ["pt", "pt-br"]
    
    for plan_id, plan_data in PLAN_LIMITS.items():
        if plan_id != "free_trial":  # Don't show trial as a purchasable plan
            price = plan_data.get("price_brl", 0) if is_brazil else plan_data.get("price_usd", 0)
            currency = "BRL" if is_brazil else "USD"
            currency_symbol = "R$" if is_brazil else "$"
            
            plans.append({
                "id": plan_id,
                "name": plan_data["name"] if is_portuguese else plan_data.get("name_en", plan_data["name"]),
                "price": price,
                "price_formatted": f"{currency_symbol} {price:.2f}".replace(".", ",") if is_brazil else f"{currency_symbol}{price:.2f}",
                "currency": currency,
                "max_athletes": plan_data["max_athletes"],
                "history_months": plan_data["history_months"],
                "advanced_analytics": plan_data.get("advanced_analytics", False),
                "ai_insights": plan_data.get("ai_insights", False),
                "fatigue_alerts": plan_data.get("fatigue_alerts", False),
                "multi_user": plan_data.get("multi_user", False),
                "max_users": plan_data.get("max_users", 1),
                "features": plan_data.get("features", []),
                "trial_days": plan_data.get("trial_days", 7),
                "billing_period_days": plan_data.get("billing_period_days", 30),
                "auto_renew": plan_data.get("auto_renew", True),
                "description": plan_data.get("description_pt" if is_portuguese else "description_en", ""),
                "features_list": plan_data.get("features_list_pt" if is_portuguese else "features_list_en", []),
                "limitations": plan_data.get("limitations_pt" if is_portuguese else "limitations_en", []),
                "popular": plan_data.get("popular", False),
            })
    return plans

@router.get("/subscription/current", response_model=SubscriptionResponse)
async def get_current_subscription(
    lang: str = "pt", 
    region: str = "BR",
    current_user: dict = Depends(get_current_user)
):
    """Get current user's subscription status"""
    user_id = current_user["_id"]
    is_brazil = region.upper() == "BR"
    
    # Get subscription from database
    subscription = await db.subscriptions.find_one({
        "user_id": user_id,
        "status": {"$in": ["active", "trial"]}
    })
    
    # Count current athletes
    athlete_count = await db.athletes.count_documents({"coach_id": user_id})
    
    if not subscription:
        # No confirmed purchase: the server never creates a trial by itself
        # (the 7-day trial only comes from the App Store via RevenueCat)
        subscription = {"plan": "free_trial", "status": "expired"}
    
    plan = subscription.get("plan", "free_trial")
    plan_limits = PLAN_LIMITS.get(plan, PLAN_LIMITS["free_trial"])
    status = subscription.get("status", "trial")
    
    # Get price based on region
    price = plan_limits.get("price_brl", 0) if is_brazil else plan_limits.get("price_usd", 0)
    
    # Calculate days remaining
    days_remaining = None
    trial_end_str = None
    if subscription.get("trial_end_date"):
        trial_end = subscription["trial_end_date"]
        if isinstance(trial_end, str):
            trial_end = datetime.fromisoformat(trial_end)
        days_remaining = max(0, (trial_end - datetime.utcnow()).days)
        trial_end_str = trial_end.strftime("%Y-%m-%d")
        
        # Check if trial expired
        if datetime.utcnow() > trial_end and status == "trial":
            await db.subscriptions.update_one(
                {"_id": subscription.get("_id")},
                {"$set": {"status": "expired"}}
            )
            status = "expired"
    
    # Calculate limits reached
    max_athletes = plan_limits.get("max_athletes", 25)
    limits_reached = {
        "athletes": athlete_count >= max_athletes if max_athletes > 0 else False,
        "advanced_analytics": not plan_limits.get("advanced_analytics", False),
        "ai_insights": not plan_limits.get("ai_insights", False),
    }
    
    return SubscriptionResponse(
        plan=plan,
        plan_name=plan_limits.get("name", "Trial"),
        status=status,
        price=price,
        max_athletes=max_athletes,
        current_athletes=athlete_count,
        history_months=plan_limits.get("history_months", 3),
        days_remaining=days_remaining,
        trial_end_date=trial_end_str,
        features={
            "advanced_analytics": plan_limits.get("advanced_analytics", False),
            "ai_insights": plan_limits.get("ai_insights", False),
            "fatigue_alerts": plan_limits.get("fatigue_alerts", False),
            "multi_user": plan_limits.get("multi_user", False),
            "priority_support": plan_limits.get("priority_support", False),
        },
        limits_reached=limits_reached
    )

# POST /subscription/subscribe was removed: it created plans without a confirmed purchase.
# A subscription is only created by a confirmed RevenueCat event (webhook).

@router.post("/subscription/cancel")
async def cancel_subscription(current_user: dict = Depends(get_current_user)):
    """Cancel current subscription"""
    user_id = current_user["_id"]
    
    result = await db.subscriptions.update_one(
        {"user_id": user_id, "status": {"$in": ["active", "trial"]}},
        {"$set": {"status": "cancelled", "cancelled_at": datetime.utcnow()}}
    )
    
    if result.modified_count == 0:
        raise HTTPException(status_code=404, detail="No active subscription found")
    
    return {"message": "Subscription cancelled successfully"}

# POST /subscription/restore was removed: it reactivated plans without checking the store.
# Restoring is done in the app through RevenueCat (Apple confirms the active purchase).

@router.get("/subscription/check-feature/{feature}")
async def check_feature_access(
    feature: str,
    current_user: dict = Depends(get_current_user)
):
    """Check if user has access to a specific feature"""
    user_id = current_user["_id"]
    
    subscription = await db.subscriptions.find_one({
        "user_id": user_id,
        "status": {"$in": ["active", "trial"]}
    })
    
    if not subscription:
        return {"has_access": False, "reason": "no_subscription"}
    
    plan = subscription.get("plan", "free_trial")
    plan_limits = PLAN_LIMITS.get(plan, PLAN_LIMITS["free_trial"])
    
    # Check trial expiration
    if subscription.get("status") == "trial":
        trial_end = subscription.get("trial_end_date")
        if trial_end:
            if isinstance(trial_end, str):
                trial_end = datetime.fromisoformat(trial_end)
            if datetime.utcnow() > trial_end:
                return {"has_access": False, "reason": "trial_expired"}
    
    # Check feature access
    feature_map = {
        "advanced_analytics": plan_limits.get("advanced_analytics", False),
        "ai_insights": plan_limits.get("ai_insights", False),
        "fatigue_alerts": plan_limits.get("fatigue_alerts", False),
        "athlete_comparison": "athlete_comparison" in plan_limits.get("features", []) or "all" in plan_limits.get("features", []),
    }
    
    has_access = feature_map.get(feature, False)
    
    return {
        "has_access": has_access,
        "feature": feature,
        "plan": plan,
        "upgrade_required": not has_access
    }

# ============= UNIVERSAL LINKS / DEEP LINKS CONFIGURATION =============
# These routes serve the verification files needed for iOS Universal Links and Android App Links
# Note: In production, these files should be served from the root domain (.well-known/)
# For now, we provide them via /api/well-known for testing purposes

@router.get("/well-known/apple-app-site-association")
async def apple_app_site_association():
    """Serve Apple App Site Association file for iOS Universal Links"""
    return JSONResponse(
        content={
            "applinks": {
                "apps": [],
                "details": [
                    {
                        "appID": "TEAM_ID.com.loadmanager.app",
                        "paths": [
                            "/wellness-form/*",
                            "/wellness/*"
                        ]
                    }
                ]
            },
            "webcredentials": {
                "apps": [
                    "TEAM_ID.com.loadmanager.app"
                ]
            }
        },
        headers={
            "Content-Type": "application/json"
        }
    )

@router.get("/well-known/assetlinks.json")
async def android_asset_links():
    """Serve Asset Links file for Android App Links"""
    return JSONResponse(
        content=[
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": "com.loadmanager.app",
                    "sha256_cert_fingerprints": [
                        "SHA256_FINGERPRINT_PLACEHOLDER"
                    ]
                }
            }
        ],
        headers={
            "Content-Type": "application/json"
        }
    )

# ============= REVENUECAT WEBHOOK INTEGRATION =============
# These endpoints handle webhook events from RevenueCat for subscription management

REVENUECAT_WEBHOOK_SECRET = os.environ.get('REVENUECAT_WEBHOOK_SECRET', '')

class RevenueCatEventData(BaseModel):
    """RevenueCat webhook event. In the official format everything, including
    "type" and "id", is inside "event"; unknown fields are ignored.
    app_user_id is optional because some events (e.g. TRANSFER) do not send it."""
    id: str
    type: str
    app_user_id: Optional[str] = None
    original_app_user_id: Optional[str] = None
    aliases: Optional[List[str]] = None
    event_timestamp_ms: Optional[int] = None
    product_id: Optional[str] = None
    new_product_id: Optional[str] = None
    period_type: Optional[str] = None  # TRIAL, INTRO, NORMAL, PROMOTIONAL, PREPAID
    purchased_at_ms: Optional[int] = None
    expiration_at_ms: Optional[int] = None
    environment: Optional[str] = None  # SANDBOX or PRODUCTION
    entitlement_ids: Optional[List[str]] = None
    currency: Optional[str] = None
    price: Optional[float] = None
    cancel_reason: Optional[str] = None
    expiration_reason: Optional[str] = None
    store: Optional[str] = None  # APP_STORE, PLAY_STORE

class RevenueCatWebhookPayload(BaseModel):
    """RevenueCat webhook payload: only "event" and "api_version" at the top level"""
    event: RevenueCatEventData
    api_version: Optional[str] = None

async def verify_revenuecat_webhook(authorization: Optional[str]) -> bool:
    """Verify webhook authenticity using the authorization header.
    Fail-closed: without a configured secret, no event is accepted."""
    secret = (os.environ.get('REVENUECAT_WEBHOOK_SECRET') or '').strip()
    if not secret:
        logging.error("RevenueCat webhook secret not configured: rejecting event")
        return False
    if not authorization:
        return False
    # Constant-time comparison (accepts the value with or without the "Bearer " prefix)
    provided = authorization.strip()
    if provided.lower().startswith("bearer "):
        provided = provided[7:].strip()
    return hmac.compare_digest(provided.encode(), secret.encode())

def _utc_from_ms(ms: Optional[int]) -> Optional[datetime]:
    """RevenueCat sends milliseconds; the database stores naive UTC datetimes."""
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).replace(tzinfo=None)

async def _find_webhook_user_id(event: RevenueCatEventData) -> Optional[str]:
    """App account that owns the purchase, or None for anonymous purchases
    ("$RCAnonymousID:..."), which are not linked to any account."""
    for candidate in [event.app_user_id, event.original_app_user_id, *(event.aliases or [])]:
        if candidate and ObjectId.is_valid(candidate):
            if await db.users.find_one(
                {"_id": ObjectId(candidate), "account_deletion_status": {"$ne": "DELETED"}}, {"_id": 1}
            ):
                return candidate
    return None

@router.post("/webhooks/revenuecat")
async def handle_revenuecat_webhook(
    request: Request,
    authorization: Optional[str] = Header(None)
):
    """
    Handle RevenueCat webhooks for subscription events.
    
    Event types handled:
    - INITIAL_PURCHASE / RENEWAL: access granted (status "trial" during the free trial)
    - CANCELLATION: auto-renew turned off, access kept until the period ends
    - UNCANCELLATION: auto-renew turned back on
    - EXPIRATION: access ends
    - BILLING_ISSUE: Payment failed
    - PRODUCT_CHANGE: User changed plan
    """
    # Authorization comes first: always required (no secret configured = everything refused)
    if not await verify_revenuecat_webhook(authorization):
        logging.warning("RevenueCat webhook: Invalid or missing authorization, event refused")
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    try:
        event = RevenueCatWebhookPayload.model_validate_json(await request.body()).event
    except ValidationError as e:
        fields = [".".join(str(part) for part in err["loc"]) for err in e.errors()]
        logging.error(f"RevenueCat webhook: unexpected format, fields={fields}")
        raise HTTPException(status_code=422, detail="Invalid RevenueCat event")
    
    logging.info(f"RevenueCat webhook received: type={event.type}, id={event.id}")
    
    if event.type == "TEST":
        return {"status": "success", "message": "Test event received"}
    
    # Only an event that finished is a duplicate; one that failed before is tried again
    existing_event = await db.webhook_events.find_one({"event_id": event.id})
    if existing_event and existing_event.get("processed"):
        logging.info(f"RevenueCat webhook: Duplicate event {event.id}, skipping")
        return {"status": "duplicate", "message": "Event already processed"}
    
    # Log the event for audit trail
    await db.webhook_events.update_one(
        {"event_id": event.id},
        {
            "$set": {
                "event_type": event.type,
                "app_user_id": event.app_user_id,
                "product_id": event.product_id,
                "raw_payload": event.model_dump(),
                "processed": False,
            },
            "$setOnInsert": {"received_at": datetime.utcnow()},
        },
        upsert=True
    )
    
    try:
        user_id = await _find_webhook_user_id(event)
        if user_id is None:
            # Kept for the record, but no subscription is created without a known account
            logging.warning(f"RevenueCat webhook: event {event.id} has no linked account")
            await db.webhook_events.update_one({"event_id": event.id}, {"$set": {"unlinked": True}})
            return {"status": "unlinked", "message": "Event stored without a linked account"}
        
        handler = REVENUECAT_EVENT_HANDLERS.get(event.type)
        if handler:
            await handler(user_id, event)
        else:
            logging.info(f"RevenueCat webhook: Unhandled event type {event.type}")
        
        await db.webhook_events.update_one(
            {"event_id": event.id},
            {
                "$set": {"processed": True, "processed_at": datetime.utcnow(), "user_id": user_id},
                "$unset": {"error": "", "unlinked": ""},
            }
        )
        
        return {"status": "success", "message": f"Event {event.type} processed"}
        
    except Exception as e:
        logging.error(f"RevenueCat webhook error: {str(e)}")
        await db.webhook_events.update_one(
            {"event_id": event.id},
            {"$set": {"processed": False, "error": str(e)}}
        )
        raise HTTPException(status_code=500, detail="Internal server error")

async def _newer_period_exists(user_id: str, event: RevenueCatEventData) -> bool:
    """True when the account already has a period that ends after the one in this event
    (events can arrive late or out of order)."""
    ends_at = _utc_from_ms(event.expiration_at_ms)
    if ends_at is None:
        return False
    current = await db.subscriptions.find_one({"user_id": user_id, "source": "revenuecat"})
    current_end = (current or {}).get("current_period_end")
    # 1s tolerance: the database keeps milliseconds only
    return bool(current_end and current_end > ends_at + timedelta(seconds=1))

async def handle_purchase(user_id: str, event: RevenueCatEventData):
    """First purchase or renewal: grants access until the end of the period"""
    if await _newer_period_exists(user_id, event):
        logging.info(f"RevenueCat: older {event.type} ignored for user {user_id}")
        return
    
    now = datetime.utcnow()
    is_trial = (event.period_type or "").upper() == "TRIAL"
    expires_at = _utc_from_ms(event.expiration_at_ms)
    update = {
        "$set": {
            "plan": "pro",
            "status": "trial" if is_trial else "active",
            "period_type": event.period_type,
            "trial_end_date": expires_at if is_trial else None,
            "current_period_end": expires_at,
            "auto_renew": True,
            "cancel_reason": None,
            "cancelled_at": None,
            "billing_issue": False,
            "store": event.store,
            "product_id": event.product_id,
            "entitlement_ids": event.entitlement_ids,
            "environment": event.environment,
            "currency": event.currency,
            "price": event.price,
            "updated_at": now,
        },
        "$setOnInsert": {
            "start_date": _utc_from_ms(event.purchased_at_ms) or now,
            "created_at": now,
        },
    }
    if event.type == "RENEWAL":
        update["$inc"] = {"renewal_count": 1}
    
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"}, update, upsert=True
    )
    logging.info(f"RevenueCat: {event.type} recorded for user {user_id}")

async def handle_cancellation(user_id: str, event: RevenueCatEventData):
    """Auto-renew turned off. Access is kept: only EXPIRATION ends it"""
    now = datetime.utcnow()
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"},
        {"$set": {
            "auto_renew": False,
            "cancel_reason": event.cancel_reason,
            "cancelled_at": now,
            "updated_at": now,
        }}
    )
    logging.info(f"RevenueCat: Auto-renew off for user {user_id}, reason: {event.cancel_reason}")

async def handle_uncancellation(user_id: str, event: RevenueCatEventData):
    """Auto-renew turned back on before the period ended"""
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"},
        {"$set": {
            "auto_renew": True,
            "cancel_reason": None,
            "cancelled_at": None,
            "updated_at": datetime.utcnow(),
        }}
    )
    logging.info(f"RevenueCat: Auto-renew on for user {user_id}")

async def handle_expiration(user_id: str, event: RevenueCatEventData):
    """The paid or trial period ended: access ends"""
    if await _newer_period_exists(user_id, event):
        logging.info(f"RevenueCat: older EXPIRATION ignored for user {user_id}")
        return
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"},
        {"$set": {
            "status": "expired",
            "auto_renew": False,
            "expiration_reason": event.expiration_reason,
            "updated_at": datetime.utcnow(),
        }}
    )
    logging.info(f"RevenueCat: Subscription expired for user {user_id}")

async def handle_billing_issue(user_id: str, event: RevenueCatEventData):
    """Handle billing issue event"""
    now = datetime.utcnow()
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"},
        {"$set": {"billing_issue": True, "billing_issue_at": now, "updated_at": now}}
    )
    logging.warning(f"RevenueCat: Billing issue for user {user_id}")

async def handle_product_change(user_id: str, event: RevenueCatEventData):
    """User asked to change plan. The new period arrives in its own purchase or renewal event"""
    await db.subscriptions.update_one(
        {"user_id": user_id, "source": "revenuecat"},
        {"$set": {
            "pending_product_id": event.new_product_id or event.product_id,
            "updated_at": datetime.utcnow(),
        }}
    )
    logging.info(f"RevenueCat: Product change requested by user {user_id}")

REVENUECAT_EVENT_HANDLERS = {
    "INITIAL_PURCHASE": handle_purchase,
    "RENEWAL": handle_purchase,
    "CANCELLATION": handle_cancellation,
    "UNCANCELLATION": handle_uncancellation,
    "EXPIRATION": handle_expiration,
    "BILLING_ISSUE": handle_billing_issue,
    "PRODUCT_CHANGE": handle_product_change,
}

@router.get("/subscription/revenuecat-status/{app_user_id}")
async def get_revenuecat_subscription_status(
    app_user_id: str,
    current_user: dict = Depends(get_current_user)
):
    """
    Get subscription status from local database (synced via RevenueCat webhooks).
    This is used to verify subscription status on the backend.
    """
    # Security: Only allow users to check their own subscription
    if current_user["_id"] != app_user_id:
        raise HTTPException(status_code=403, detail="Not authorized to view this subscription")
    
    subscription = await db.subscriptions.find_one({
        "user_id": app_user_id,
        "source": "revenuecat"
    })
    
    if not subscription:
        return {
            "is_active": False,
            "status": "NO_SUBSCRIPTION",
            "message": "No RevenueCat subscription found"
        }
    
    # Check if expired
    is_expired = False
    if subscription.get("current_period_end"):
        is_expired = subscription["current_period_end"] < datetime.utcnow()
    
    return {
        "is_active": subscription.get("status") in ("active", "trial") and not is_expired,
        "status": subscription.get("status", "unknown"),
        "product_id": subscription.get("product_id"),
        "store": subscription.get("store"),
        "expires_at": subscription.get("current_period_end").isoformat() if subscription.get("current_period_end") else None,
        "environment": subscription.get("environment"),
        "has_billing_issue": subscription.get("billing_issue", False)
    }

