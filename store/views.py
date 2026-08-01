from django.shortcuts import render
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status
from .serializers import RegisterSerializer, UserSerializer
from rest_framework.permissions import AllowAny
from .models import Product, Category
from .serializers import ProductSerializer, CategorySerializer
from rest_framework.generics import get_object_or_404
from rest_framework.permissions import IsAuthenticated
from .models import Cart, CartItem
from .serializers import CartSerializer, CartItemSerializer
from .models import Order, OrderItem
import stripe
from django.conf import settings
from django.core.mail import send_mail
 
@api_view(['POST'])
@permission_classes([AllowAny])
def register_view(request):
    serializer = RegisterSerializer(data=request.data)
    if serializer.is_valid():
        user = serializer.save()
        return Response(
            {'message': 'User created successfully', 'user': UserSerializer(user).data},
            status=status.HTTP_201_CREATED,
        )
    return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

@api_view(['GET'])
@permission_classes([AllowAny])
def get_categories(request):
    categories = Category.objects.all()
    return Response(CategorySerializer(categories, many=True).data)
 
@api_view(['GET'])
@permission_classes([AllowAny])
def get_products(request):
    products = Product.objects.all()
    serializer = ProductSerializer(products, many=True, context={'request': request})
    return Response(serializer.data)
 
@api_view(['GET'])
@permission_classes([AllowAny])
def get_product(request, pk):
    try:
        product = Product.objects.get(id=pk)
    except Product.DoesNotExist:
        return Response({'error': 'Product not found'}, status=404)
    serializer = ProductSerializer(product, context={'request': request})
    return Response(serializer.data)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_cart(request):
    cart, _ = Cart.objects.get_or_create(user=request.user)
    return Response(CartSerializer(cart).data)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def add_to_cart(request):
    product_id = request.data.get('product_id')
    product = get_object_or_404(Product, id=product_id)

    cart, _ = Cart.objects.get_or_create(user=request.user)

    quantity = int(request.data.get('quantity', 1))

    item, created = CartItem.objects.get_or_create(
        cart=cart,
        product=product
    )

    if created:
        item.quantity = quantity
    else:
        item.quantity += quantity

    item.save()

    return Response({
        'message': 'Product added to cart',
        'cart': CartSerializer(cart).data
    })
 
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def update_cart_quantity(request):
    item_id = request.data.get('item_id')
    quantity = request.data.get('quantity')
    if not item_id or quantity is None:
        return Response({'error': 'Item ID and quantity are required'}, status=400)
 
    item = get_object_or_404(CartItem, id=item_id)
    if int(quantity) < 1:
        item.delete()
        return Response({'message': 'Item removed (quantity was less than 1)'})
 
    item.quantity = quantity
    item.save()
    return Response(CartItemSerializer(item).data)
 
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def remove_from_cart(request):
    item_id = request.data.get('item_id')
    CartItem.objects.filter(id=item_id).delete()
    return Response({'message': 'Item removed from cart'})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_order(request):
    data = request.data
    phone = str(data.get('phone', ''))
    address = data.get('address', '')
 
    if not phone.isdigit() or len(phone) < 10:
        return Response({'error': 'Invalid phone number'}, status=400)
 
    cart, _ = Cart.objects.get_or_create(user=request.user)
    if not cart.items.exists():
        return Response({'error': 'Cart is empty'}, status=400)
 
    total = sum(item.subtotal for item in cart.items.all())
    order = Order.objects.create(
        user=request.user, total_amount=total,
        status='cod', address=address, phone=phone,
    )
    for item in cart.items.all():
        OrderItem.objects.create(
            order=order, product=item.product,
            quantity=item.quantity, price=item.product.price,
        )
    cart.items.all().delete()
    return Response({'message': 'Order Placed Successfully', 'order_id': order.id})



stripe.api_key = settings.STRIPE_SECRET_KEY
 
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def create_checkout_session(request):
    cart, _ = Cart.objects.get_or_create(user=request.user)
    if not cart.items.exists():
        return Response({'error': 'Cart is empty'}, status=400)
 
    line_items, total = [], 0
    for item in cart.items.all():
        total += item.product.price * item.quantity
        line_items.append({
            'price_data': {
                'currency': 'usd',
                'product_data': {'name': item.product.name},
                'unit_amount': int(item.product.price * 100),
            },
            'quantity': item.quantity,
        })
 
    order = Order.objects.create(user=request.user, total_amount=total, status='pending')
    for item in cart.items.all():
        OrderItem.objects.create(
            order=order, product=item.product,
            quantity=item.quantity, price=item.product.price,
        )
 
    checkout_session = stripe.checkout.Session.create(
        payment_method_types=['card'],
        line_items=line_items,
        mode='payment',
        success_url=settings.DOMAIN + '/success/',
        cancel_url=settings.DOMAIN + '/cancel/',
        metadata={'order_id': order.id},
    )
    return Response({'checkout_url': checkout_session.url, 'order_id': order.id})
 
 
@api_view(['POST'])
@permission_classes([AllowAny])
def stripe_webhook(request):
    payload = request.body
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE')
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, settings.STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.error.SignatureVerificationError):
        return Response(status=400)
 
    if event['type'] == 'checkout.session.completed':
        session = event['data']['object']
        order_id = session['metadata'].get('order_id')
        try:
            order = Order.objects.get(id=order_id)
            order.status = 'paid'
            order.save()
 
            cart, _ = Cart.objects.get_or_create(user=order.user)
            message = f'Hello {order.user.username},\n\nYour payment was successful.\nOrder ID: {order.id}\nTotal: ${order.total_amount}'
            send_mail('Payment Successful', message, settings.EMAIL_HOST_USER, [order.user.email], fail_silently=False)
            cart.items.all().delete()
        except Order.DoesNotExist:
            pass
 
    return Response(status=200)
